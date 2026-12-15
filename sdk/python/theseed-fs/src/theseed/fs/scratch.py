"""A private scratch directory: made in a trusted parent, pinned by descriptor, written and removed only through it.

Its parent is chosen explicitly (`TMPDIR` when set, else the system defaults, never the working directory) and must be
one nobody else can rename entries in. The parent and the directory are opened once; every directory and file below is
created relative to a descriptor (`mkdir(dir_fd=)`, `O_CREAT|O_EXCL|O_NOFOLLOW`), so renaming the directory or an
ancestor while it is in use cannot redirect a write, and removal goes through the descriptors too. Needs the POSIX
descriptor-relative calls (`fs_support_problem()` says what is missing), or the windows backend.

On Windows (`WindowsScratch`) the parent is `TMPDIR` when set, else the user's own temporary directory (`TEMP`, then
`TMP`); the directory is made there with a protected DACL that grants the current user alone full access, and is held as
a handle: every directory and file below it is created exclusively relative to a handle, read back through a PackRoot
pinned to that handle, and removed through handles, the directory itself last, wherever it has been moved by then.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from pathlib import Path

from theseed.core.text import bounded_repr

from . import _posix, _windows


def _names(rel) -> list[str]:
    """The components of `rel` (a `/`-separated path or a sequence of names) as plain names below the scratch
    directory: `..`, `.`, an empty name, one holding a separator (an absolute path given as one component included) is
    refused (ScratchError), before anything is made."""
    from .access import _plain_parts
    try:
        return list(_plain_parts(rel))
    except OSError:
        raise ScratchError("not a plain path below the private scratch directory") from None


class ScratchError(Exception):
    """The scratch directory cannot be made, written, checked or opened; the message says why and quotes no content."""


REMOVED_SCRATCH = "the private scratch directory was removed: nothing more is made, read or checked in it"


TEMP_PARENT_DEFAULTS = ("/tmp", "/var/tmp", "/usr/tmp")   # tried in this order only when TMPDIR is unset
SHOWN_PATH_CHARS = 120                # characters of a candidate parent a message quotes

#: Every open happens before its type is known: a name that was a regular file when it was listed can be a
#: FIFO by the time it is opened. None of them may block the single-threaded server: O_NONBLOCK makes open() on a
#: FIFO return at once. O_NOCTTY keeps a terminal device from becoming the controlling terminal. A flag this
#: platform lacks reads as 0 here, which is why fs_support_problem() checks for each of them first.
_FD_FLAGS = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0))
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _FD_FLAGS
_NO_FD_OPS = "descriptor-relative filesystem access is not available on this platform"
#: Creating a file below a directory descriptor: never through a symlink, never over a name that exists.
_CREATE_FLAGS = (os.O_WRONLY | getattr(os, "O_CREAT", 0) | getattr(os, "O_EXCL", 0)
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOCTTY", 0))
_SCRATCH_DIR_MODE = 0o700
_SCRATCH_FILE_MODE = 0o600


def fs_support_problem() -> str | None:
    """Why descriptor-relative filesystem access cannot be relied on here (None when it can).

    The scratch directory needs `dir_fd=` operations (creating and removing what is in it), `scandir` on a
    descriptor and the no-follow / no-block / directory-only open flags, and the runtime's reads need its own
    descriptor-relative opens (`HAVE_DIR_FD`). The windows backend provides the same through handles. Nothing falls
    back to a weaker mode: a platform that has neither is refused before the first filesystem access.
    """
    if not _posix.HAVE_DIR_FD and _windows.available():
        return None
    missing = [name for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC")
               if not hasattr(os, name)]
    if missing:
        return "this platform has no " + ", ".join(f"os.{name}" for name in missing)
    for label, function, supported in (
            ("open(dir_fd=...)", os.open, os.supports_dir_fd),
            ("stat(dir_fd=...)", os.stat, os.supports_dir_fd),
            ("mkdir(dir_fd=...)", os.mkdir, os.supports_dir_fd),
            ("unlink(dir_fd=...)", os.unlink, os.supports_dir_fd),
            ("rmdir(dir_fd=...)", os.rmdir, os.supports_dir_fd),
            ("stat(follow_symlinks=False)", os.stat, os.supports_follow_symlinks),
            ("scandir(<directory descriptor>)", os.scandir, os.supports_fd)):
        if function not in supported:
            return f"this platform has no {label}"
    if not _posix.HAVE_DIR_FD:
        return "the runtime has no descriptor-relative opens here (runtime.HAVE_DIR_FD)"
    return None


def _open_error(exc: OSError, label: str, dir_fd: int | None = None,
                name: str | None = None) -> ScratchError:
    if exc.errno in (errno.ELOOP, errno.ENOTDIR) and dir_fd is not None and name is not None:
        try:                     # Linux reports ENOTDIR for O_NOFOLLOW|O_DIRECTORY on a symlink
            if stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                return ScratchError(f"{label}: symlinks are refused")
        except OSError:
            pass
    if exc.errno == errno.ELOOP:
        return ScratchError(f"{label}: symlinks are refused")
    if exc.errno == errno.ENOENT:
        return ScratchError(f"{label}: not found")
    if exc.errno == errno.ENOTDIR:
        return ScratchError(f"{label}: not a directory")
    return ScratchError(f"{label}: cannot be opened ({exc.strerror or exc})")


def _same_object(dir_fd: int, name: str, fd: int, label: str) -> None:
    """The opened descriptor must be the inode `name` points at: no symlink, no swap.

    `label` is how the entry is named in an error message.
    """
    try:
        named = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except NotImplementedError:
        raise ScratchError(_NO_FD_OPS) from None
    except OSError as exc:
        raise _open_error(exc, label, dir_fd, name) from None
    opened = os.fstat(fd)
    if (named.st_dev, named.st_ino) != (opened.st_dev, opened.st_ino):
        raise ScratchError(f"{label}: is a symlink, or changed while it was being opened; "
                        "refusing to read it")


def reopen(dir_fd: int, label: str) -> int:
    """A new descriptor, with its own directory position, for the directory `dir_fd` names.

    It is opened as "." relative to the descriptor, so it is the same inode and never a path lookup.
    It is deliberately not os.dup(): a duplicate shares the open file description, and on some
    filesystems (btrfs, for one) a directory read through a description opened earlier does not list
    the entries created after that open, which would hide every file written after the directory was made.
    """
    try:
        return os.open(".", _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise _open_error(exc, label) from None


# ----- writing: only ever relative to a pinned directory descriptor


def make_dir_at(parent_fd: int, name: str) -> int:
    """Create the directory `name` below a directory descriptor and open it: the new descriptor.

    Created with mkdirat (an existing name, a symlink included, is an error, never reused) and opened
    with O_NOFOLLOW; the descriptor must be the very directory that was just created. The caller closes it.
    A name no file can have (`_posix.unspellable`) is a ScratchError like every other refused name.
    """
    try:
        os.mkdir(_posix.check_spelling(name), _SCRATCH_DIR_MODE, dir_fd=parent_fd)
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None
    try:
        _same_object(parent_fd, name, fd, "the private scratch directory")
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_file_at(parent_fd: int, name: str, data: bytes) -> None:
    """Create the file `name` below a directory descriptor (O_CREAT|O_EXCL|O_NOFOLLOW) and write `data` into it.

    The bytes go out through os.fdopen on the descriptor that was just created, not through a path.
    The file object never owns the descriptor (`closefd=False`) and it is closed exactly once, here: a
    termination signal can arrive at any bytecode boundary, including in the middle of os.fdopen, and
    two owners of one descriptor would close it twice -- and the second close would raise in place of
    the signal's exception, which is how a request to stop gets lost. A name no file can have
    (`_posix.unspellable`) is a ScratchError like every other refused name.
    """
    try:
        fd = os.open(_posix.check_spelling(name), _CREATE_FLAGS, _SCRATCH_FILE_MODE, dir_fd=parent_fd)
    except OSError as exc:
        raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:          # flushed when the block ends
            handle.write(data)
    except OSError as exc:
        raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None
    finally:
        os.close(fd)


MOVED_SCRATCH = ("the private scratch directory was moved or replaced while the call was running; "
                 "refusing to use it")


def temp_parent_candidates() -> list[str]:
    """Where the scratch directory may be made: `TMPDIR` alone when it is set, else the system defaults.

    The choice is explicit. A configured TMPDIR is the operator's decision, so nothing is tried behind
    it; with none, `/tmp`, `/var/tmp` and `/usr/tmp` are tried in that order. The current directory is
    never a candidate, which Python's own tempfile module would fall back to at the very end.
    """
    configured = os.environ.get("TMPDIR")
    if configured:
        return [configured]
    if _windows_scratch():
        return [value for value in (os.environ.get("TEMP"), os.environ.get("TMP")) if value]
    return list(TEMP_PARENT_DEFAULTS)


def _windows_scratch() -> bool:
    """Whether scratch directories are made by the windows backend here."""
    return not _posix.HAVE_DIR_FD and _windows.available()


def trust_problem(info: os.stat_result) -> str | None:
    """Why a directory cannot be the parent of a private directory (None when it can).

    Trusted means that nobody else can rename or replace the entries in it: owned by this server's user
    or root, and writable by neither its group nor others unless it is sticky (as /tmp is). That holds for the
    server's own group too: nothing here can tell a private group from one shared with other users, and a member of a
    shared one could swap a new entry between its creation and its opening.
    """
    if not stat.S_ISDIR(info.st_mode):
        return "is not a directory"
    if info.st_uid not in (0, os.geteuid()):
        return f"is owned by another user (uid {info.st_uid})"
    others = stat.S_IWOTH | stat.S_IWGRP
    if info.st_mode & others and not info.st_mode & stat.S_ISVTX:
        return (f"is writable by other users (mode {stat.S_IMODE(info.st_mode):04o}) and is not sticky, "
                "so they could rename what is inside it")
    return None


def open_temp_parent(path: str) -> int:
    """The trusted parent directory, opened once: a symlink in `path` is resolved by the kernel, once."""
    if not os.path.isabs(path):
        raise ScratchError("is not an absolute path")
    try:
        fd = os.open(_posix.check_spelling(path), _DIR_FLAGS & ~os.O_NOFOLLOW)
    except OSError as exc:
        raise ScratchError(f"cannot be opened ({exc.strerror or exc})") from None
    try:
        problem = trust_problem(os.fstat(fd))
        if problem:
            raise ScratchError(problem)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _empty_directory(top_fd: int) -> list[str]:
    """Remove everything below an open directory, through descriptors only (no path is looked up).

    Iterative; a symlink is unlinked, never followed. Returns what could not be removed.
    """
    problems: list[str] = []

    def listing(fd: int) -> list[tuple[str, bool]]:
        with os.scandir(fd) as entries:
            return [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]

    try:
        stack: list[tuple[int, list[tuple[str, bool]], str | None, int | None]] = [
            (top_fd, listing(top_fd), None, None)]
    except OSError as exc:
        return [f"cannot be listed ({exc.strerror or exc})"]
    try:
        while stack:
            fd, entries, name, parent_fd = stack[-1]
            if entries:
                child, is_dir = entries.pop()
                try:
                    if is_dir:
                        sub = os.open(child, _DIR_FLAGS, dir_fd=fd)
                        try:
                            stack.append((sub, listing(sub), child, fd))
                        except BaseException:
                            os.close(sub)
                            raise
                    else:
                        os.unlink(child, dir_fd=fd)
                except OSError as exc:
                    problems.append(f"{child}: {exc.strerror or exc}")
                continue
            stack.pop()
            if parent_fd is not None:
                os.close(fd)
                try:
                    os.rmdir(name, dir_fd=parent_fd)
                except OSError as exc:
                    problems.append(f"{name}: {exc.strerror or exc}")
    finally:
        for fd, _entries, _name, parent_fd in stack:
            if parent_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
    return problems


class Scratch:
    """The private directory one call works in: pinned by descriptor, written and removed only through it.

    Its parent and the directory itself are opened once, when it is made, and every directory and file
    below it is created relative to a descriptor. Renaming the scratch directory, or any ancestor of it,
    afterwards therefore cannot redirect a write. The runtime reads what was written *by path*, so
    `verify()` checks that the path still names the pinned directory (the caller asks before and after).
    """

    def __init__(self, parent_fd: int, parent_path: str, name: str, fd: int):
        self.parent_fd, self.name, self.fd = parent_fd, name, fd
        self.path = Path(parent_path) / name
        info = os.fstat(fd)
        self.identity = (info.st_dev, info.st_ino)
        self._dirs: dict[tuple[str, ...], int] = {}
        self._removed = False

    @classmethod
    def make(cls, parent_fd: int, parent_path: str) -> "Scratch":
        """A new `seed-mcp-<random>` directory (mode 0700) in the trusted parent; takes over `parent_fd`."""
        for _ in range(32):
            name = "seed-mcp-" + secrets.token_hex(8)
            try:
                os.mkdir(name, _SCRATCH_DIR_MODE, dir_fd=parent_fd)
            except FileExistsError:
                continue
            except OSError as exc:
                raise ScratchError(f"cannot create a directory there ({exc.strerror or exc})") from None
            try:
                fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=parent_fd)
                raise ScratchError(f"cannot open the directory it made ({exc.strerror or exc})") from None
            try:
                _same_object(parent_fd, name, fd, "the private scratch directory")
                return cls(parent_fd, parent_path, name, fd)
            except BaseException:
                os.close(fd)
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=parent_fd)
                raise
        raise ScratchError("cannot find an unused name for the directory")

    def _live(self) -> None:
        """Raise ScratchError once the directory was removed: its descriptors were given back, and their numbers may by
        now be another directory's, so nothing is made, read or checked through them again."""
        if self._removed:
            raise ScratchError(REMOVED_SCRATCH)

    def dir(self, parts: list[str] | tuple[str, ...]) -> int:
        """The descriptor of a directory below the scratch directory, creating it (and its parents) once. Every
        component is a plain name (`_names`)."""
        self._live()
        key = tuple(_names(list(parts)))
        if not key:
            return self.fd
        fd = self._dirs.get(key)
        if fd is None:
            fd = self._dirs[key] = make_dir_at(self.dir(key[:-1]), key[-1])
        return fd

    def write(self, rel, data: bytes) -> None:
        """Create the file `<scratch>/rel` (a `/`-separated path, or its parts; its directories as needed) and write
        `data` to it. Every component, of a string or of a sequence, is a plain name (`_names`: no separator, no
        absolute path), and every name is created exclusively below its parent's descriptor: one that exists already is
        refused too (ScratchError)."""
        self._live()
        parts = _names(rel)
        if not parts:
            raise ScratchError("a file name is needed")
        write_file_at(self.dir(parts[:-1]), parts[-1], data)

    def root(self) -> "PackRoot":
        """The scratch directory as a PackRoot, pinned to the directory this Scratch made (opened from its descriptor,
        never by name): what is read through it is what was written, wherever the directory's name points by then."""
        from .access import PackRoot
        self._live()
        return PackRoot(self.path, self.path, reopen(self.fd, "the private scratch directory"), "posix")

    def verify(self) -> None:
        """The path the runtime will read still names the pinned directory: nothing moved or replaced it."""
        self._live()
        try:
            info = os.lstat(self.path)
        except OSError:
            raise ScratchError(MOVED_SCRATCH) from None
        if (info.st_dev, info.st_ino) != self.identity or not stat.S_ISDIR(info.st_mode):
            raise ScratchError(MOVED_SCRATCH)

    def _where_now(self) -> str | None:
        """The path the pinned directory has now (procfs on Linux, F_GETPATH on macOS); None if unknown."""
        try:
            path = os.readlink(f"/proc/self/fd/{self.fd}")
        except OSError:
            try:
                import fcntl
                raw = fcntl.fcntl(self.fd, fcntl.F_GETPATH, b"\0" * 1024)
                path = os.fsdecode(raw.split(b"\0", 1)[0])
            except (ImportError, AttributeError, OSError):
                return None
        if not path.startswith("/") or path.endswith(" (deleted)"):
            return None
        try:
            info = os.lstat(path)
        except OSError:
            return None
        same = (info.st_dev, info.st_ino) == self.identity and stat.S_ISDIR(info.st_mode)
        return path if same else None

    def _remove_from(self, parent_fd: int, name: str) -> bool:
        """Remove the entry `name` of the directory open as `parent_fd` when it is this directory itself, looked at as
        itself relative to that descriptor right before the removal; whether it was."""
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if (info.st_dev, info.st_ino) != self.identity or not stat.S_ISDIR(info.st_mode):
            return False
        os.rmdir(name, dir_fd=parent_fd)
        return True

    def _remove_entry(self) -> list[str]:
        """Remove the (now empty) directory itself: by its name in the pinned parent while that name still
        is this directory, otherwise where it was moved to, by its name there relative to a descriptor of the
        directory it is in now, once that name is found to be this directory too: never by a path, which a
        link swapped in for a directory on the way would send elsewhere."""
        moved_away = [f"it was moved away from {self.name!r}; its contents are removed and the empty "
                      "directory is left where it went"]
        try:
            if os.fstat(self.fd).st_nlink == 0:
                return []                       # somebody already removed it
            if self._remove_from(self.parent_fd, self.name):
                return []
            moved = self._where_now()
            if moved is None:
                return moved_away
            parent = os.open(os.path.dirname(moved), _DIR_FLAGS)
            try:
                return [] if self._remove_from(parent, os.path.basename(moved)) else moved_away
            finally:
                os.close(parent)
        except OSError as exc:
            return [exc.strerror or str(exc)]

    def remove(self) -> list[str]:
        """Remove everything, through the pinned descriptors; what cannot be removed is returned, one line each
        (`could not remove <path>: <why>`), for the caller to report.

        Once only: the descriptors are closed here and forgotten, and neither a second call nor any other operation
        (ScratchError) may use a number that has meanwhile been given to something else.
        """
        if self._removed:
            return []
        self._removed = True
        problems: list[str] = []
        try:
            for fd in self._dirs.values():
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._dirs.clear()
            try:
                # Listed through a descriptor of its own: one opened before the entries were created may
                # not list them (btrfs), and the pinned one was opened before anything was written.
                fresh = reopen(self.fd, "the private scratch directory")
            except ScratchError as exc:
                problems.append(str(exc))
            else:
                try:
                    problems += _empty_directory(fresh)
                finally:
                    os.close(fresh)
            problems += self._remove_entry()
        finally:
            for fd in (self.fd, self.parent_fd):
                with contextlib.suppress(OSError):
                    os.close(fd)
            self.fd = self.parent_fd = None             # given back: the numbers are no longer this directory's
        return [f"could not remove {self.path}: {message}" for message in problems]


class WindowsScratch:
    """The private directory one call works in, on the windows backend: made with the private DACL, held as a handle,
    written, read back and removed through handles only (see the module docstring). The same interface as `Scratch`:
    `path`, `write()`, `verify()`, `root()`, `remove()`."""

    def __init__(self, parent_path: str, name: str, handle):
        self.name, self.handle = name, handle
        self.path = Path(parent_path) / name
        self.identity = _windows.identity(handle)
        self._dirs: dict[tuple[str, ...], object] = {}
        self._removed = False

    @classmethod
    def make(cls, parent_path: str) -> "WindowsScratch":
        """A new `seed-mcp-<random>` directory in `parent_path` (an absolute path to a directory)."""
        if not os.path.isabs(parent_path):
            raise ScratchError("is not an absolute path")
        try:
            parent = _windows.open_root(parent_path)
        except OSError as exc:
            raise ScratchError(f"cannot be opened ({exc.strerror or exc})") from None
        with parent:
            for _ in range(32):
                name = "seed-mcp-" + secrets.token_hex(8)
                try:
                    handle = _windows.make_directory(parent, name, private=True,
                                                     access=_windows.DIRECTORY_ACCESS | _windows.DELETE)
                except FileExistsError:
                    continue
                except OSError as exc:
                    raise ScratchError(f"cannot create a directory there ({exc.strerror or exc})") from None
                return cls(parent_path, name, handle)
        raise ScratchError("cannot find an unused name for the directory")

    def _live(self) -> None:
        """Raise ScratchError once the directory was removed: its handles were closed, and nothing goes through them."""
        if self._removed:
            raise ScratchError(REMOVED_SCRATCH)

    def dir(self, parts) -> object:
        """The handle of a directory below the scratch directory, made (exclusively, private) the first time; every
        component a plain name (`_names`, then the Windows name rules)."""
        self._live()
        key = tuple(_names(list(parts)))
        if not key:
            return self.handle
        held = self._dirs.get(key)
        if held is None:
            parent = self.dir(key[:-1])
            try:
                held = self._dirs[key] = _windows.make_directory(parent, key[-1], private=True)
            except OSError as exc:
                raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None
        return held

    def write(self, rel, data: bytes) -> None:
        """Create the file `<scratch>/rel` exclusively (its directories as needed) and write `data` to it; a name that is
        not plain, or one that exists already, is refused (ScratchError)."""
        self._live()
        parts = _names(rel)
        if not parts:
            raise ScratchError("a file name is needed")
        try:
            created = _windows.create_file(self.dir(parts[:-1]), parts[-1], private=True)
        except OSError as exc:
            raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None
        with created:
            try:
                _windows.write_all(created, data)
            except OSError as exc:
                raise ScratchError(f"cannot write the private scratch directory: {exc.strerror or exc}") from None

    def root(self):
        """The scratch directory as a PackRoot pinned to the handle this WindowsScratch made."""
        from .access import PackRoot
        self._live()
        return PackRoot(self.path, self.path, None, _windows.NAME, _windows.reopen(self.handle))

    def verify(self) -> None:
        """The path the runtime names still leads to the pinned directory itself (not to a link, not elsewhere)."""
        self._live()
        if _windows.path_identity(self.path) != self.identity:
            raise ScratchError(MOVED_SCRATCH)

    def remove(self) -> list[str]:
        """Remove everything through the handles, then the directory itself through its own handle (wherever it is
        now); what cannot be removed, one line each. Once only."""
        if self._removed:
            return []
        self._removed = True
        problems: list[str] = []
        try:
            for held in self._dirs.values():
                held.close()
            self._dirs.clear()
            problems += _windows.remove_tree(self.handle)
            try:
                _windows.delete(self.handle)
            except OSError as exc:
                problems.append(exc.strerror or str(exc))
        finally:
            self.handle.close()
        return [f"could not remove {self.path}: {message}" for message in problems]


def create_scratch() -> Scratch:
    """Make the private scratch directory in a trusted parent (see temp_parent_candidates, trust_problem)."""
    explicit = bool(os.environ.get("TMPDIR"))
    problems: list[str] = []
    if _windows_scratch():
        for path in temp_parent_candidates():
            try:
                return WindowsScratch.make(path)
            except ScratchError as exc:
                problems.append(f"{'TMPDIR ' if explicit else ''}{bounded_repr(path, SHOWN_PATH_CHARS)} {exc}")
        raise ScratchError("cannot create the private temporary directory (" + "; ".join(problems or ["TEMP is not set"])
                           + "); TMPDIR, or else TEMP, must name an absolute path of a directory you can write")
    for path in temp_parent_candidates():
        where = f"{'TMPDIR ' if explicit else ''}{bounded_repr(path, SHOWN_PATH_CHARS)}"
        try:
            parent_fd = open_temp_parent(path)
        except ScratchError as exc:
            problems.append(f"{where} {exc}")
            continue
        try:
            return Scratch.make(parent_fd, path)
        except ScratchError as exc:
            os.close(parent_fd)
            problems.append(f"{where}: {exc}")
    raise ScratchError("cannot create the private temporary directory (" + "; ".join(problems)
                    + "); TMPDIR must name an absolute path of a directory you own that other users cannot "
                    "write to (or a sticky one such as /tmp)")
