"""How fast the server asks the model provider, one pace for all turns (`play.ModelCalls`).

A provider that is asked more than it takes answers 429, and says for how long nothing more is taken (`Retry-After`). Every turn that finds this
out by itself, and asks again at once, is refused again and lost. So

* nobody asks while it said to wait (`refused`). There are three kinds of calls (KINDS), by the service they go to: `text` (whatever is
  asked of the text model: plans, narrations, support, a recall's choice made `via: text`), `decision` (a decision service of its own) and
  `embedding`. A refusal of one says nothing of the others, but that a call a turn can do without also leaves the text model alone;
* no more texts are asked for in any minute than `per_minute` says (0: the operator set no number), and, for LEARNED_SECONDS after a
  refusal, than LEARNED_SHARE of what was sent in the minute before it, but never less than LEARNED_LEAST for that;
* a turn begins only when there is room for the TURN_TEXTS it needs beside all that was kept for others (`ModelCalls.keep`), and those are
  kept for it, one for its first plan and one for its first narration: what somebody else asks for besides (a rewrite, support) finds room beside them or waits.

Times are `time.monotonic()`. No lock of its own: whoever holds one asks it under that.
"""

from __future__ import annotations

import math
from collections import deque

MINUTE = 60.0
HOLD_SECONDS = 15.0              # how long nothing is asked after a refusal that does not say
HOLD_MOST = 120.0                # ... and at most, whatever it says: then the next call finds out
LEARNED_SHARE = 0.8
LEAST_A_MINUTE = 20              # what an operator may set at least: a handful of turns wait for each other then, and for support
LEARNED_LEAST = LEAST_A_MINUTE   # a refusal that had another reason does not bring the world to a stand; also when fewer were sent
LEARNED_SECONDS = 600.0
TURN_TEXTS = 2                   # a plan and a narration
KINDS = ("text", "decision", "embedding")


class Pace:
    def __init__(self, per_minute: int = 0):
        self.per_minute = per_minute
        self.sent: deque[float] = deque()         # when each text of the last minute was asked for
        self.held = dict.fromkeys(KINDS, 0.0)     # until when nothing of a kind is asked for
        self.learned, self.learned_until = math.inf, 0.0

    def allowed(self, now: float) -> float:
        """How many texts a minute."""
        return min(self.per_minute or math.inf, self.learned if now < self.learned_until else math.inf)

    def opens(self, now: float, *, spare: int = 0, sent=None) -> float:
        """When one more text may be asked for with room for `spare` others (now, when it may be at once). `sent` are the times to
        go by, for whoever reckons ahead."""
        most, start = self.allowed(now), max(now, self.held["text"])
        if most is math.inf:
            return start
        times = [at for at in (self.sent if sent is None else sent) if at > now - MINUTE]
        over = len(times) + spare + 1 - int(most)            # so many of them have to be a minute old first
        opens = start if over <= 0 else max(start, times[over - 1] + MINUTE) if over <= len(times) else math.inf
        if now < self.learned_until < opens:
            return self.opens(self.learned_until, spare=spare, sent=times)
        return opens

    def opens_beside(self, now: float, kind: str, needed: bool) -> float:
        """When a call of a kind that is no text may be made: one the turn does without (not `needed`) not while the text model takes nothing."""
        return max(now, self.held[kind], 0.0 if needed else self.held["text"])

    def asked(self, now: float) -> None:
        """A text is asked for now."""
        while self.sent and self.sent[0] <= now - MINUTE:
            self.sent.popleft()
        self.sent.append(now)

    def not_asked(self, at: float) -> None:
        """The text that was to be asked for at `at` never was."""
        if at in self.sent:
            self.sent.remove(at)

    def refused(self, now: float, seconds: float | None, kind: str = "text") -> bool:
        """The provider took no call of this kind and said to wait so long (None: it did not say). True for the first of them: those that
        were on their way with it say nothing new."""
        first = now >= self.held[kind]
        if first and kind == "text":
            before = sum(at > now - MINUTE for at in self.sent)
            self.learned, self.learned_until = max(LEARNED_LEAST, min(int(before * LEARNED_SHARE), self.allowed(now))), now + LEARNED_SECONDS
        wait = HOLD_SECONDS if seconds is None else min(max(1.0, seconds), HOLD_MOST)
        self.held[kind] = max(self.held[kind], now + wait)
        return first
