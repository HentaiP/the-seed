"""What a deployment keeps outside <data>: the directory of `play.erasure_log`, and the way to a persona file.

On POSIX a directory is reached from `/`, one step after another, each opened below the descriptor of the one before it
(`way_in`): what is looked at is what is gone through, and nobody can put another directory there in between. A link on the
way is no refusal (`/var` is one on macOS): it is read and followed here, each step of where it leads looked at as any
other. The erasure log's directory is then held open for as long as the server runs (`Outside`), and the log and what is
beside it are opened, replaced and removed below that descriptor, never by their path again. Windows has no such calls, and
access lists say there who may do what: there it is the path.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat

#: what a directory on the way is opened with: to be gone through, which is no leave to read it (Linux; elsewhere it is read)
_STEP = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
MAX_LINKS = 40


class OthersMayChange(Exception):
    """Somebody but the server's user and root may put another directory in the place of `path`, or of what is in it: `why`."""

    def __init__(self, path: str, why: str):
        super().__init__(f"{path} {why}")
        self.path, self.why = path, why


def _ours(info: os.stat_result) -> bool:
    return info.st_uid in (0, os.geteuid())


def _judge(path: str, info: os.stat_result) -> None:
    if not _ours(info):
        raise OthersMayChange(path, f"is another user's (uid {info.st_uid})")
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:         # (in a sticky one nobody moves what is another's)
        raise OthersMayChange(path, f"is one others may change (mode {stat.S_IMODE(info.st_mode):04o})")


def way_in(place: str, *, judged: bool = True, whole: bool = False) -> tuple[int, bool]:
    """(POSIX) The directory `place` (an absolute path), open; and whether nobody but the server's user and root gets into it.
    With `judged`, OthersMayChange when anybody else could have another directory stand there: every directory something is
    looked up in on the way is the server's user's or root's, and nobody else may change it but where it is sticky; so is
    every link. None of that is asked below a directory only the server's user, or root, can enter. `whole`: it is, and of
    `place` itself too. OSError when it cannot be reached. The caller closes it."""
    way = [("/", os.open("/", _STEP), False)]                 # each directory gone through: its path, open, whether others are kept out
    rest, links = place.split("/")[::-1], 0
    try:
        while True:
            while rest and rest[-1] in ("", "."):
                rest.pop()
            path, at, closed = way[-1]
            info = os.fstat(at)
            if judged and not closed and (rest or whole):
                _judge(path, info)
            closed = closed or not whole and _ours(info) and not info.st_mode & 0o011
            if not rest:
                way.pop()
                return at, closed
            name = rest.pop()
            if name == "..":
                if len(way) > 1:
                    os.close(way.pop()[1])
                continue
            below, info = f"{path.rstrip('/')}/{name}", os.stat(name, dir_fd=at, follow_symlinks=False)
            if not stat.S_ISLNK(info.st_mode):
                way.append((below, os.open(name, _STEP, dir_fd=at), closed))
                continue
            links += 1
            if links > MAX_LINKS:
                raise OSError(errno.ELOOP, os.strerror(errno.ELOOP))
            if judged and not closed and not _ours(info):
                raise OthersMayChange(below, f"is a link of another user's (uid {info.st_uid})")
            target = os.readlink(name, dir_fd=at)
            while target.startswith("/") and len(way) > 1:
                os.close(way.pop()[1])
            rest += target.split("/")[::-1]
    finally:
        for _, fd, _ in way:
            os.close(fd)


def has_file_name(log: str) -> bool:
    """Check the raw path before pathlib drops a trailing separator or dot, accepting either separator."""
    name = os.path.basename(log.replace("\\", "/"))
    if os.name == "nt":                          # the log and log + suffix must agree on the same base name
        if not name or name.endswith((".", " ")) or ":" in name:
            return False
        if hasattr(os.path, "isreserved"):
            return not os.path.isreserved(name)
        from pathlib import PureWindowsPath
        return not PureWindowsPath(name).is_reserved()
    return name not in ("", ".", "..")


def looked_at(log: str, said: str) -> bool:
    """Whether what a run script says it looked at on the host (`SEED_ERASURE_CHECKED`: a directory, by its path in here) is the
    directory the log is in: that path itself, with no link on the way. Of any other, one below it too, it says nothing."""
    place = os.path.dirname(log)
    return os.path.isabs(said) and os.path.normpath(place) == os.path.normpath(said) == os.path.realpath(place)


class Outside:
    """The erasure log and what is beside it, each named by what comes after the log's own name ("" is the log). `judged`:
    whether who else may change them is asked (OthersMayChange, `way_in`)."""

    def __init__(self, log: str, *, judged: bool):
        if not has_file_name(log):
            raise OSError(errno.EINVAL, "play.erasure_log needs a file name")
        self.log, self.judged, self.closed = log, judged, False
        self.place, self.name = os.path.split(log)
        self.fd: int | None = None
        self.out_of_reach = True                  # nobody else gets into the directory: what is in it is asked no more
        if os.name == "posix":
            step, self.out_of_reach = way_in(self.place, judged=judged)
            try:                                  # to be read: that is what syncs it
                self.fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=step)
            finally:
                os.close(step)

    def _at(self, suffix: str) -> tuple[str, dict]:
        """How the file is named to the system: below the directory that is held. OSError when that is not the one its path
        leads to any more: what is written would not be where the next start, or a restore, reads it. (Not asked where a run
        script looked: a container's mount stays what it was made of, and Docker Desktop may number its files anew.)"""
        if self.closed:
            raise OSError(errno.EBADF, "the server let go of it")
        if self.fd is None:
            return self.log + suffix, {}
        if self.judged:
            held, now = os.fstat(self.fd), None
            with contextlib.suppress(FileNotFoundError):      # (it would read as if the file were not there)
                now = os.stat(self.place)
            if now is None or (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino):
                raise OSError(errno.ESTALE, "another directory is in its place since the server started, or none")
        return self.name + suffix, {"dir_fd": self.fd}

    def itself(self) -> os.stat_result:
        """What the directory that is held is."""
        return os.fstat(self.fd)

    def look(self, suffix: str = "") -> os.stat_result | None:
        """What is there, itself, or None."""
        name, at = self._at(suffix)
        with contextlib.suppress(FileNotFoundError):
            return os.stat(name, follow_symlinks=False, **at)
        return None

    def open(self, suffix: str, flags: int) -> int:
        """It opened: a file of its own, and nothing else. No link is followed (it could lead into <data>, or to a file of
        somebody's), a FIFO is not waited for, and a file with another name is not taken: what is written there would be
        written elsewhere too. FileNotFoundError when it is not there."""
        found = self.look(suffix)
        if found is not None and stat.S_ISLNK(found.st_mode):              # (where the open cannot say so; elsewhere O_NOFOLLOW does)
            raise OSError(errno.ELOOP, "it is a link")
        name, at = self._at(suffix)
        fd = os.open(name, flags | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_CLOEXEC", 0), 0o600, **at)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError(errno.EINVAL, "it is not a regular file")
            if info.st_nlink > 1:
                raise OSError(errno.EMLINK, "it has another name (a hard link)")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def remove(self, suffix: str) -> None:
        name, at = self._at(suffix)
        os.unlink(name, **at)

    def replace(self, suffix: str, target: str) -> None:
        """What is at `suffix` in the place of what is at `target`, the new name on the disk too."""
        (old, at), (new, _) = self._at(suffix), self._at(target)
        os.replace(old, new, **({"src_dir_fd": self.fd, "dst_dir_fd": self.fd} if at else {}))
        self.sync()

    def sync(self) -> None:
        if self.fd is not None:
            os.fsync(self.fd)

    def close(self) -> None:
        self.closed = True
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)
