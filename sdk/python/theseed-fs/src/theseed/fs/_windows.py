"""The Windows backend of theseed.fs: its interface and selection hook, not yet its implementation.

Windows has no descriptor-relative opens. A PackRoot there will instead refuse every reparse point on the way (junctions
and symbolic links alike) and, after opening a file, compare its identity (volume serial number and file index) with
what the path resolved to, so a swap between the look and the open is caught. Until that exists `available()` is false,
`backend_name()` never names this backend, and Windows runs the fallback backend, which it does report.
"""

from __future__ import annotations

NAME = "windows"


def available() -> bool:
    """Whether this backend serves the running platform: not yet, anywhere."""
    return False


class WindowsRoot:
    """What the Windows backend will provide: the operations of a PackRoot (`open`, `read_bytes`, `listdir`, `exists`,
    `kind`, `is_dir`, `close`), with reparse points refused and every open checked by file identity."""

    def __init__(self, path):
        raise NotImplementedError("the windows backend of theseed.fs is not implemented yet")

    @classmethod
    def open(cls, path) -> "WindowsRoot":
        return cls(path)

    def read_bytes(self, rel, *, limit: int) -> bytes:
        raise NotImplementedError

    def listdir(self, rel=".", *, limit: int | None = None):
        raise NotImplementedError

    def exists(self, rel) -> bool:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError
