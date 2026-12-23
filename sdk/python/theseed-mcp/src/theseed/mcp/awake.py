"""A signal that comes just before the main thread begins to wait is not waited past.

Python notes a signal at once and runs its handler when the main thread comes back to Python code. A wait for a line is cut
short by a signal that comes during it; one that comes in the moment before (the call is on its way to the system already),
or that the system gives to another thread, is only noted, and the process would go on waiting until somebody types. So a
thread of its own is told of every signal as it is noted (`signal.set_wakeup_fd`) and sends it to the main thread again until
its handler has run. Whoever installs the handlers keeps what was asked, acts on it once, and lets what comes later be.

On Windows nothing is done: no wait is cut short by a signal there, and an idle process hears of Ctrl+Break with the next line.
"""

from __future__ import annotations

import os
import signal
import threading
import time

#: how long the handler is given before the signal is sent again
PATIENCE_SECONDS = 0.1

_stop = None                                      # ends the thread there is


def listen(numbers, handled) -> None:
    """From now on none of these signals is waited past; `handled()` says whether a handler has run. (Not off the main thread, nor
    where somebody else is told of signals already.)"""
    global _stop
    if os.name != "posix" or threading.current_thread() is not threading.main_thread():
        return
    stop()
    main, numbers, over = threading.get_ident(), frozenset(numbers), []
    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    before = signal.set_wakeup_fd(write_end, warn_on_full_buffer=False)
    if before != -1:
        signal.set_wakeup_fd(before)
        os.close(read_end), os.close(write_end)
        return

    def run() -> None:
        signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())         # (they are the main thread's)
        while noted := os.read(read_end, 64):
            for number in numbers.intersection(noted):
                time.sleep(PATIENCE_SECONDS)
                while not handled() and not over:
                    signal.pthread_kill(main, number)
                    time.sleep(PATIENCE_SECONDS)
        os.close(read_end)
    thread = threading.Thread(target=run, name="signals", daemon=True)
    thread.start()

    def end() -> None:
        signal.set_wakeup_fd(-1)
        over.append(True)
        os.close(write_end)
        thread.join(5)
    _stop = end


def stop() -> None:
    """The thread ends, and nothing it had open stays open. (Off the main thread nothing is done: it is not that one's.)"""
    global _stop
    if threading.current_thread() is not threading.main_thread():
        return
    end, _stop = _stop, None
    if end is not None:
        end()
