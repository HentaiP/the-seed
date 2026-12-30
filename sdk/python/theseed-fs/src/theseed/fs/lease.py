"""Who may write a save: one lease at a time, and nothing is written without it.

A save directory has one writer (a play session, a shared world). `SaveRoot.take_lease` gives it a `Lease`; whoever comes
next gets one of their own, and the one before is *ended*: for good, with the reason. Everything that changes the disk, and
everything that changes an NPC memory, happens inside `lease.using()`: an ended lease lets nobody in, and it is ended only
once whoever is inside has left. So a change is made whole by the writer of the moment, or not at all, and there is no
moment at which two may write, nor one at which a change that was begun is still to come.

A write handle carries its lease (`SaveRoot.leased`): the handle of a writer that is over writes nothing, whatever code holds
it and whether that code asks or not. What only reads has no lease, and none can be made of it: it is opened again.
"""

from __future__ import annotations

import contextlib
import os
import threading


#: why a process that was forked changes nothing under a lease of the one it came from
FORKED = "this process was forked from the one that has the save open"


class LeaseEnded(RuntimeError):
    """The lease was ended: whoever holds it changes nothing any more. The message says why."""


class LeaseHeld(RuntimeError):
    """Another has the lease, and is not made to give it up."""


class Lease:
    """The right to change one save, until it is ended (see the module docstring). It is *open* until somebody asks for its end;
    then it is *closing*: nobody new goes in, and whoever is inside finishes what they are at, every write of it; and once they
    left it is *over*, for good. Whether it lets something be changed is a question of who asks: `refusal`."""

    def __init__(self, *, idle: bool = False) -> None:
        #: why it was asked to end, or None while nobody did
        self.why: str | None = None
        #: why it is over, or None while it is not: nobody is inside any more, and nothing is still to come
        self.ended: str | None = None
        #: whether it was ended by its own root being closed, and not because somebody else has what it was the right to: whoever
        #: had it may ask for another, and go on, when nothing was changed since
        self.closed = False
        #: whether it is held for nobody yet (a host that holds a save before it knows who plays it): whoever asks may have it
        self.idle = idle
        self._pid = os.getpid()
        self._turn = threading.Condition(threading.Lock())
        self._inside: dict[int, int] = {}                     # thread id -> how many uses deep it is
        self._paused: int | None = None                       # the thread nobody else goes in before (`paused`)

    @property
    def open(self) -> bool:
        """Whether nobody asked for its end."""
        return self.why is None

    @property
    def inside(self) -> bool:
        """Whether the calling thread is in the middle of a change under it."""
        return threading.get_ident() in self._inside

    def refusal(self) -> str | None:
        """Why the calling thread may not change anything under it now, or None when it may: every judge of that asks here. A thread
        that is inside may, until it has left, whoever asked for the end meanwhile."""
        if os.getpid() != self._pid:
            return FORKED
        return None if self.inside else self.why

    @contextlib.contextmanager
    def using(self):
        """One change, however many writes it takes. LeaseEnded once its end was asked for; a thread inside goes in again. (A process
        that was forked has none of its own: two would write. It opens the save anew, once its parent closed it.)"""
        me = threading.get_ident()
        with self._turn:
            while self._paused not in (None, me) and me not in self._inside and self.open and os.getpid() == self._pid:
                self._turn.wait()
            why = self.refusal()
            if why is not None:
                raise LeaseEnded(why)
            self._inside[me] = self._inside.get(me, 0) + 1
        try:
            yield self
        finally:
            with self._turn:
                self._inside[me] -= 1
                if not self._inside[me]:
                    del self._inside[me]
                    self._settle()

    def _settle(self) -> None:
        """(under `_turn`) It is over once its end was asked for and nobody is inside; whoever waits looks again."""
        if self.why is not None and not self._inside:
            self.ended = self.why
        self._turn.notify_all()

    @contextlib.contextmanager
    def paused(self):
        """The block in which nobody is inside, and whoever comes waits: for somebody who has to see what the holder left before it is
        known whether the lease is to be ended. It goes on after the block as if nothing had been, unless it was ended there, and
        so it does when the waiting is interrupted. RuntimeError from inside a change of the very same thread."""
        me = threading.get_ident()
        if self.inside:
            raise RuntimeError("a save is not given up from inside a change of it")
        try:
            with self._turn:
                while self._paused is not None:
                    self._turn.wait()
                self._paused = me
                while self._inside:
                    self._turn.wait()
            yield self
        finally:
            with self._turn:
                if self._paused == me:
                    self._paused = None
                self._turn.notify_all()

    def end(self, why: str, *, closed: bool = False) -> None:
        """End it: from now on nobody goes in, and this returns once nobody is inside. The first reason stands (`closed`: that its
        root was closed). RuntimeError, and nothing is ended, from inside a change of the very same thread: it would wait for
        itself. (In a process that was forked it is only over: whoever was inside is in the one it came from.)"""
        if os.getpid() != self._pid:
            self.why = self.ended = self.why or why
            return
        with self._turn:
            if self.inside:
                raise RuntimeError("a save is not given up from inside a change of it")
            if self.why is None:
                self.why, self.closed = why, closed
            self._settle()                                     # (whoever waits for a pause to end, too)
            while self._inside:
                self._turn.wait()
