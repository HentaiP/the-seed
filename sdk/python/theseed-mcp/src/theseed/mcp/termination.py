"""Termination requests, and the sections of a call that hold them back.

A transport that serves the tools installs `_exit_on_signal` as the handler of its termination signals
(`theseed.mcp.stdio` does it for SIGTERM, SIGHUP and SIGINT, and Ctrl+Break on Windows). The handler turns the signal
into TerminationSignal wherever the main thread is, unless a section that must not be cut in half is open (creating or
removing the scratch directory, `theseed.mcp.tools.private_scratch`): then it only notes the signal, and the section
raises it once it closes. Whatever became of that exception, `_terminating` keeps the request, for the serve loop to
look at between messages. No signal is named or installed here.
"""

from __future__ import annotations


class TerminationSignal(BaseException):
    """Raised by the SIGTERM handler so `with` blocks can clean up.

    A BaseException on purpose: no `except Exception`, `except SystemExit` or `except OSError`
    anywhere in the server or in the runtime it calls may turn "the supervisor asked us to
    stop" into an ordinary tool error.
    """

    def __init__(self, signum: int):
        super().__init__(f"terminated by signal {signum}")
        self.signum = signum
        self.code = 128 + signum


#: SIGTERM turns into an exception wherever the main thread happens to be (Python runs its signal
#: handlers between bytecodes). Creating and removing the scratch directory must not be cut in half,
#: so while `_critical` is non-zero the handler only notes the signal and the code that holds the
#: section raises it when the section is over. Masking the signal at the OS level would not do: a
#: signal whose C-level handler already ran before the mask still gets its Python handler afterwards.
_critical = 0
_pending: int | None = None
#: The signal number once a termination signal has been received, whatever became of the exception it
#: raised. The exception is the fast path out; this is the guarantee: the serve loop looks at it between
#: messages, so a request to stop cannot be lost by an error handler that replaced the exception.
_terminating: int | None = None


def _exit_on_signal(signum, _frame) -> None:
    """Turn a termination signal into an exception no error handler can swallow (or defer it). The first one: what comes while the
    server is on its way out interrupts nothing of that."""
    global _pending, _terminating
    if _terminating is not None:
        return
    _terminating = signum
    if _critical:
        _pending = signum
        return
    raise TerminationSignal(signum)


def _hold(received: int | None = None) -> None:
    """Enter a section in which a termination signal is deferred; `received` is one that has already landed."""
    global _critical, _pending
    _critical += 1
    if received is not None:
        _pending = received


def _release() -> None:
    """Leave it; a signal that arrived meanwhile is raised here, once nothing is left to protect."""
    global _critical, _pending
    _critical -= 1
    if _critical == 0 and _pending is not None:
        signum, _pending = _pending, None
        raise TerminationSignal(signum)
