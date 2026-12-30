"""How a `seed` command ends when it is asked to: the one place the command line names a signal.

SIGTERM and SIGHUP on POSIX, and Ctrl+Break (SIGBREAK) on Windows, become `Terminated`, and Ctrl+C is KeyboardInterrupt on
both, raised once, wherever the main thread is, so that every `finally` runs on the way out (a report being written is
replaced whole or not at all, a probe world is released) and none is cut short by a second one. What was asked is kept:
`check` raises it again where the exception was lost. None of them is waited past (`theseed.mcp.awake`). A signal the platform
does not have is skipped, and one the command was started with ignored (`nohup`, a background job) stays ignored.
"""

from __future__ import annotations

import signal

from theseed.mcp import awake

TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP", "SIGBREAK")

_asked: int | None = None                         # the signal that asked the command to end


class Terminated(BaseException):
    """A termination request. A BaseException, so that no `except Exception` on the way turns it into an ordinary error;
    the command exits with `code` (128 + the signal number)."""

    def __init__(self, signum: int):
        super().__init__(f"terminated by signal {signum}")
        self.signum = signum
        self.code = 128 + signum


def _on_signal(signum, _frame) -> None:
    global _asked
    if _asked is None:
        _asked = signum
        check()


def check() -> None:
    """Raise what the command was asked to end with, if it was: before it waits, and before it does anything with what came."""
    if _asked is not None:
        raise KeyboardInterrupt if _asked == signal.SIGINT else Terminated(_asked)


def install() -> list[str]:
    """Install the handler for every termination signal this platform has, and for Ctrl+C; the names installed."""
    global _asked
    _asked, installed = None, []
    for name in (*TERMINATION_SIGNALS, "SIGINT"):
        number = getattr(signal, name, None)
        try:
            if number is None or signal.getsignal(number) is signal.SIG_IGN:
                continue
            signal.signal(number, _on_signal)
        except (ValueError, OSError):        # not the main thread, or a signal that cannot be handled here
            continue
        installed.append(name)
    awake.listen([getattr(signal, name) for name in installed], lambda: _asked is not None)
    return installed


def uninstall() -> None:
    """The command is over: what `install` had open is closed. (The handlers stay, for whoever goes on in this process.)"""
    global _asked
    awake.stop()
    _asked = None
