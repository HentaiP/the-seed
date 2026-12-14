"""How a `seed` command ends when it is asked to: the one place the command line names a signal.

SIGTERM and SIGHUP on POSIX, and Ctrl+Break (SIGBREAK) on Windows, become `Terminated`, raised wherever the main thread
is, so that every `finally` runs on the way out (a report being written is replaced whole or not at all, a probe world is
released). Ctrl+C is Python's own KeyboardInterrupt on both. A signal the platform does not have is skipped.
"""

from __future__ import annotations

import signal

TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP", "SIGBREAK")


class Terminated(BaseException):
    """A termination request. A BaseException, so that no `except Exception` on the way turns it into an ordinary error;
    the command exits with `code` (128 + the signal number)."""

    def __init__(self, signum: int):
        super().__init__(f"terminated by signal {signum}")
        self.signum = signum
        self.code = 128 + signum


def _terminate(signum, _frame) -> None:
    raise Terminated(signum)


def install() -> list[str]:
    """Install the handler for every termination signal this platform has; the names installed."""
    installed = []
    for name in TERMINATION_SIGNALS:
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            signal.signal(number, _terminate)
        except (ValueError, OSError):        # not the main thread, or a signal that cannot be handled here
            continue
        installed.append(name)
    return installed
