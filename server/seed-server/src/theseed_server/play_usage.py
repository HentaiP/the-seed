"""What the play API's model calls used, one line for each turn and each message to support (RFC-0004's records).

    <data>/play/usage/YYYY-MM-DD.jsonl     only ever appended to; the day is the daily limits' (their time zone)

    {"at": "2026-12-22T14:00:00Z", "kind": "turn", "zone": "zone-a", "outcome": "voided", "reason": "repeat",
     "calls": [{"use": "narration", "again": true, "model": "...", "n": 1, "length": 0, "error": 0, "unknown": 0,
                "written": 1, "seconds": 7.4, "input": 5120, "cached": 4096, "cached_input": 5120, "no_cached": 0,
                "output": 900, "reasoning": 620, "reasoning_output": 900, "no_reasoning": 0}, ...],
     "unfinished": 0}

A line says the hour it began (UTC; what a price by the hour goes by), the zone, how it ended (a turn's `void_reason`, a code) and, for each use and model, the calls
and their tokens (`theseed.llm.usage`: null when no call of them stated a count; `unknown` counts the calls that did not
state what was sent and what came back). `cached` is a part of the input and `reasoning` of the output, and a service may
leave either out: `cached_input` is the input of the calls that did say how much of it was cached, `no_cached` how many had
input and did not (`reasoning_output` and `no_reasoning` likewise), so a share is of what is known and what is not known is
never taken for none. `written` counts the calls that write text, whatever for (a decision may be asked of a text model): of
those alone can one be cut at the limit of its length. `error` counts the ones that failed, a reply nobody could use
included. `again` is a call for what was asked before in the same turn: a plan made
again, a narration written again. It holds no player, no turn or message id, no name and no text, so nothing in it can be found by a player and a
deletion leaves it as it is. That is not to say that it is about nobody: where few people play, an hour and a zone may be
enough for someone who knows when they were there. Hence the hour and not the minute, and a retention of its own. And no
money: what a token costs is for whoever reads it to know, by the day.

A message to support is taken note of when it is accepted (`begin`), so one whose answer had not come when the server stopped
has its line too: `failed`, `server_restarted`, with the call it waited for in `unfinished`.

A turn first said to be voided and then found committed (`play.PlayService._correct`) is a second line, the same calls
with `corrects`: how the first line had it end. Whoever sums takes them away there and adds them here.

Nothing here is worth a turn. A count that cannot be read is null, whatever goes wrong is one line in the log and never
raised (`UsageLog`'s methods are called between the steps of a turn's end and of the server's stop),
and no write is made under the service lock: a turn that ended is written by the periodic work (`tick`) once every call
it made has come back, the ones it gave up on included (they are paid for all the same).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import re
import threading
import time

from theseed.fs import PackRoot, SaveRoot
from theseed.llm import CallUsage, ModelSet, bind_session, is_configured, recording

USAGE_DIR = "usage"
FILE_RE = re.compile(r"\A([0-9]{4}-[0-9]{2}-[0-9]{2})\.jsonl\Z")
SWEEP_SECONDS = 3600
COUNTS = ("input", "cached", "output", "reasoning")
#: a part -> (its whole, the sum of the wholes it was stated of, how many calls had a whole and did not state it)
PARTS = {"cached": ("input", "cached_input", "no_cached"), "reasoning": ("output", "reasoning_output", "no_reasoning")}
#: what a text call was for, by the name of the schema it was asked with
USES = {"turn_plan": "plan", "turn": "narration", "support_reply": "support", "decision": "decision"}


class Tally:
    """The calls of one turn (or one message). Its calls end in threads of their own, some after the turn did."""

    def __init__(self, pending: int = 0):
        self.lock = threading.Lock()
        self.calls: list[tuple[CallUsage, bool]] = []
        self.asked: set[str] = set()
        self.open = pending                       # calls that have not come back
        self.appended = False                     # confirmed on disk; accessed only by flush
        self.ended: tuple | None = None           # (outcome, reason) its line was handed over with

    def metered(self, models):
        """`models` with every call that goes upstream for a turn counted here; what is not configured stays as it is."""
        if isinstance(models, ModelSet):
            return ModelSet(text=self._around(_Text, models.text), decision=self._around(_Decision, models.decision),
                            embedding=self._around(_Embedding, models.embedding), speech=models.speech,
                            transcription=models.transcription)
        return self._around(_Text, models)

    def _around(self, kind, model):
        return kind(model, self) if is_configured(model) else model

    def call(self, capability: str, name: str, model, fn):
        """What `fn` gives, a call of `model`, counted: as its adapter says it, or, for a model that says nothing of itself (a
        host's own), as one call of unknown tokens. One that does (`tells_usage`) and said nothing sent nothing: too much
        was asked, say. That is no call."""
        with self.lock:
            self.open += 1
            again = bool(name) and name in self.asked
            self.asked.add(name)
        said: list[CallUsage] = []
        began, finish = time.monotonic(), "error"
        try:
            with recording(said.append):
                value = fn()
            if not (isinstance(value, dict) and value.get("status") == "error" and capability == "decision"):
                finish = "ok"
            return value
        finally:
            if not said and getattr(model, "tells_usage", False) is not True:
                said.append(CallUsage(capability, name, "", time.monotonic() - began, finish))
            elif said and finish == "error" and said[-1].finish == "ok":      # answered, and nothing came of the answer
                said[-1] = dataclasses.replace(said[-1], finish=finish)
            with self.lock:
                self.calls += [(one, again) for one in said]
                self.open -= 1

    def recorded(self, fn) -> None:
        """Do `fn`, the calls its adapters make in this thread counted, each as soon as it is told: what came back stays known
        though the server stops before `fn` is over. Until then one more may be on its way."""
        def heard(one: CallUsage) -> None:
            with self.lock:
                self.calls.append((one, one.name in self.asked))
                self.asked.add(one.name)
        with self.lock:
            self.open = 1
        try:
            with recording(heard):
                fn()
        finally:
            with self.lock:
                self.open = 0

    def line(self) -> tuple[list[dict], int]:
        """(the calls by use and model, how many have not come back)."""
        groups: dict[tuple, dict] = {}
        with self.lock:
            calls, unfinished = list(self.calls), self.open
        for one, again in calls:
            use = USES.get(one.name, "other") if one.capability == "text" else one.capability
            again = again and use in ("plan", "narration", "support")      # one decision a person present is no repeat
            model = one.model
            group = groups.setdefault((use, again, model), {
                "use": use, "again": again, "model": model, "n": 0, "length": 0, "error": 0, "unknown": 0,
                "written": 0, "seconds": 0.0, **dict.fromkeys(COUNTS),
                **{key: start for _, of, missing in PARTS.values() for key, start in ((of, None), (missing, 0))}})
            group["n"] += 1
            if one.finish in ("length", "error"):
                group[one.finish] += 1
            group["unknown"] += one.input is None or one.output is None and one.capability == "text"
            group["written"] += one.capability == "text" or one.finish == "length"
            group["seconds"] = round(group["seconds"] + max(0.0, one.seconds), 3)
            counts = {key: getattr(one, key) for key in COUNTS}
            for part, (whole, of, missing) in PARTS.items():
                if counts[whole] is None:
                    counts[part] = None               # a part of nobody knows what
                counts[of] = counts[whole] if counts[part] is not None else None
                group[missing] += bool(counts[whole]) and counts[part] is None
            for key, count in counts.items():
                if count is not None:
                    group[key] = (group[key] or 0) + count
        return list(groups.values()), unfinished


class _Counted:
    """A model whose calls are counted by a tally; whatever else it says of itself it says as it is."""

    def __init__(self, inner, tally: Tally):
        self.inner, self.tally = inner, tally

    def for_session(self, session_id: str):
        return type(self)(bind_session(self.inner, session_id), self.tally)

    def __getattr__(self, name):
        if name in ("inner", "tally"):
            raise AttributeError(name)
        return getattr(self.inner, name)


class _Text(_Counted):
    def chat_json(self, messages, schema, name, temperature=None):
        return self.tally.call("text", name, self.inner, lambda: self.inner.chat_json(messages, schema, name, temperature))


class _Decision(_Counted):
    def evaluate(self, state, questions):
        return self.tally.call("decision", "", self.inner, lambda: self.inner.evaluate(state, questions))


class _Embedding(_Counted):
    def embed(self, texts):
        return self.tally.call("embedding", "", self.inner, lambda: self.inner.embed(texts))


class UsageLog:
    """The files. `close` hands a tally over (cheap: it may be called under the service lock); `tick` writes."""

    def __init__(self, root: SaveRoot, timezone: str, days: int, log):
        self.root, self.days, self.log = root, days, log
        self.zone = datetime.timezone.utc
        if timezone != "UTC":
            from zoneinfo import ZoneInfo
            self.zone = ZoneInfo(timezone)
        self.lock = threading.Lock()
        self.writing = threading.Lock()
        self.waiting: list[tuple[Tally, float, dict]] = []
        self.begun: dict[Tally, tuple] = {}       # (of messages) taken note of and not ended yet: kind, when, `ended`
        self.over = False                         # the last lines are written: what ends later was told as unfinished
        self.next_sweep = 0.0

    def begin(self, kind: str, began: float, ended) -> Tally:
        """The tally of work that was accepted just now and may ask a model any moment. It ends with `close`, or with the
        server (`flush`), which asks `ended()` whether it had come to an end by itself and only not said so: `answered`,
        `failed`, or None while it waits."""
        tally = Tally(pending=1)
        with self.lock:
            if not self.over:
                self.begun[tally] = kind, began, ended
        return tally

    def forget(self, tally: Tally) -> None:
        """It never began: no line of it."""
        with self.lock:
            self.begun.pop(tally, None)

    def turn_ended(self, turn, ending: dict | None = None) -> None:
        """(`play.Turn`) How it ended is on disk, or decided at the last flush. One of before this start is passed over: its calls went with the
        process that made them."""
        try:
            rec = turn.rec if ending is None else ending
            if turn.order:
                self.close(turn.usage, "turn", rec.get("started_at") or rec["created_at"], rec["status"],
                           rec.get("void_reason") if rec["status"] == "voided" else None, rec["zone"])
        except Exception as failure:              # noqa: BLE001 - the turn's end goes on: its quota, who waits for it
            self._lost(failure)

    def _lost(self, failure: Exception) -> None:
        self.log(f"some model usage was not recorded: {type(failure).__name__}")

    def close(self, tally: Tally, kind: str, began: float, outcome: str, reason: str | None = None,
              zone: str | None = None) -> None:
        """A turn or a message ended. Said again it changes nothing, unless it ended otherwise than was said (a turn
        corrected): then that is what its line says, or, with the line written, a line that corrects it."""
        try:
            self._close(tally, kind, began, outcome, reason, zone)
        except Exception as failure:              # noqa: BLE001 - as `turn_ended`
            self._lost(failure)

    def _close(self, tally: Tally, kind: str, began: float, outcome: str, reason: str | None, zone: str | None) -> None:
        with self.lock:
            self.begun.pop(tally, None)
            if self.over:
                return
            was, tally.ended = tally.ended, (outcome, reason)
            if was == tally.ended:
                return
            said = {"kind": kind, "zone": zone, "outcome": outcome, "reason": reason}
            for one in self.waiting:
                if one[0] is tally:
                    one[2].update(outcome=outcome, reason=reason)
                    return
            if was is not None:
                said["corrects"] = {"outcome": was[0], "reason": was[1]}
            self.waiting.append((tally, began, said))

    def _day(self, at: float) -> str:
        return datetime.datetime.fromtimestamp(at, self.zone).strftime("%Y-%m-%d")

    def flush(self, *, last: bool = False) -> None:
        """Write what ended and has all its calls back; everything that ended or was only accepted, when it is the `last`
        time."""
        if last:
            with self.lock:
                begun = list(self.begun.items())
            for tally, (kind, began, ended) in begun:
                how = ended()
                if how == "answered":
                    with tally.lock:
                        tally.open = 0
                self.close(tally, kind, began, how or "failed", None if how else "server_restarted")
        with self.writing:
            self._write(last)

    def _write(self, last: bool) -> None:
        with self.lock:
            self.over = self.over or last
            ready = [one for one in self.waiting if last or not one[0].open]
            self.waiting = [one for one in self.waiting if not any(one is r for r in ready)]
        by_day: dict[str, dict[Tally, bytes]] = {}
        for tally, began, said in ready:
            try:
                if "corrects" in said and not tally.appended:
                    # A failed append may have written some lines. Neither replay nor reverse an uncertain line.
                    raise ValueError("previous append not confirmed")
                tally.appended = False
                calls, unfinished = tally.line()
                hour = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(began))
                line = {"at": hour, **said, "calls": calls, "unfinished": unfinished}
                by_day.setdefault(self._day(began), {})[tally] = (
                    (json.dumps(line, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8"))
            except Exception as failure:          # noqa: BLE001 - this line; the others are written
                self._lost(failure)
        for day, lines in by_day.items():
            try:
                # the line feed first: a line a stop cut short stays alone (an empty line is none)
                self.root.append(f"{USAGE_DIR}/{day}.jsonl", b"\n" + b"".join(lines.values()))
                for tally in lines:
                    tally.appended = True
            except Exception as failure:          # noqa: BLE001 - lost, and said so: never worth more
                self.log(f"the model usage of {len(lines)} turn(s) or message(s) could not be written: "
                         f"{type(failure).__name__}")

    def tick(self, now: float) -> None:
        self.flush()
        if now >= self.next_sweep:
            self.next_sweep = now + SWEEP_SECONDS
            self.sweep(now)

    def sweep(self, now: float) -> None:
        """Remove the files of days past the retention period."""
        try:
            # Work back in UTC: a date before 1970 need not be a valid platform timestamp.
            current = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
            try:
                cutoff = current - datetime.timedelta(days=self.days)
                oldest = cutoff.astimezone(self.zone).date().isoformat()
            except OverflowError:
                return                            # earlier than any day a usage file can name
            if self.root.kind(USAGE_DIR) != "dir":
                return
            for entry in PackRoot.listdir(self.root, USAGE_DIR, limit=65536):
                found = FILE_RE.match(entry.name)
                if entry.kind == "file" and found and found.group(1) < oldest:
                    try:
                        datetime.date.fromisoformat(found.group(1))
                    except ValueError:
                        continue
                    try:
                        self.root.remove(f"{USAGE_DIR}/{entry.name}")
                    except OSError as failure:
                        self.log(f"old model usage could not be removed: {type(failure).__name__}")
        except Exception as failure:              # noqa: BLE001 - tried again in an hour
            self.log(f"old model usage could not be removed: {type(failure).__name__}")
