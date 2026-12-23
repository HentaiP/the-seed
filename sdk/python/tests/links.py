"""Symbolic links in the tests, where this process may not make any (Windows without Developer Mode, not elevated).

    import links  # noqa: F401

From then on a test that asks for a link it cannot have is skipped, and says why: it is none that failed. Where links can be
made nothing changes. A test that can do with a junction, which needs no privilege, makes one (`directory_link`).
"""

from __future__ import annotations

import os
import unittest

NO_LINKS = "symbolic links cannot be made here (on Windows that needs Developer Mode or an elevated session)"
#: ERROR_PRIVILEGE_NOT_HELD
_NOT_ALLOWED = 1314
_symlink = os.symlink


def _or_skipped(*args, **options):
    try:
        return _symlink(*args, **options)
    except OSError as failure:
        if getattr(failure, "winerror", None) != _NOT_ALLOWED:
            raise
    raise unittest.SkipTest(NO_LINKS)


def directory_link(target, at) -> None:
    """A link at `at` to the directory `target`: a symbolic one, or a junction where that may not be."""
    try:
        os.symlink(target, at, target_is_directory=True)
    except unittest.SkipTest:
        try:
            import _winapi
        except ImportError:
            raise unittest.SkipTest(NO_LINKS) from None
        _winapi.CreateJunction(str(target), str(at))


os.symlink = _or_skipped
