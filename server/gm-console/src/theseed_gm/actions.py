"""What the console does to the world: the commands of `seed-server play admin`, each at most once.

The way in is the server's own (`theseed_server.play_admin`): one JSON file in `<data>/play/admin/inbox/`, named as the
command line names it; the running server carries it out and leaves the answer in `admin/done/`, which is read and then
removed, as the command line does. Withdrawal uses the shared inbox lock. A player is always named by their id.

Every action has an id the page made when it opened the dialog. The audit log is what remembers it: the line that says
what is about to be asked is on the disk before the command file is, so an id sent again (a second click, a request the
browser repeats, a console started again in between) finds that line and gets what became of the first one. An id whose
command may or may not have been left is `unknown` and is never sent again by itself.

    waiting      the command was left; no answer yet
    done         the server answered that it did it
    refused      the server answered that it did nothing (`REFUSED`: the codes that are said before anything is changed)
    incomplete   the server answered that it did part of it: the action is given again (with a new id)
    unknown      no answer in time, or any other answer: a failure may come after part of the work; one that has not
                 been answered is still looked for
    not_sent     the command could not be left: nothing was asked
    cancelled    taken back out of the inbox before the server took it: it was not and will not be done

What cannot be undone (`REMOVALS`) is left for the server that is there now and for `REMOVAL_SECONDS` (`only`, see
`theseed_server.play_admin`): one it has not begun by then, or that another start finds, is refused by the server, and
one still in the inbox is taken out of it here and said to be refused (`expired`). What is about a character says which.
A server that looks at these says so in its answer (`bound`); of one that did it and does not, the page says that it was not
looked at (`not_checked`): it is of a version before, which passes over them.

An id carries the time it was made (a UUID of version 7). One made longer ago than `ID_SECONDS` is refused: the log is
looked through for two months back, so an id that is still taken is always one whose first use would be found.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time

from theseed.fs import SaveRoot, kind_beneath
from theseed_server.play_admin import COMMAND_RE, COMMANDS, DONE, DONE_SECONDS, INBOX, TAKEN, from_cli, take_back
from theseed_server.play_store import MAX_FILE_BYTES, PLAY_DIR, encode

from .audit import Audit, AuditError
from .store import number

OP_ID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
CODE_RE = re.compile(r"\A([a-z][a-z_]{1,40}): ")
#: seconds without an answer before the page is told that the outcome is not known; a deletion waits for the player's
#: turn in progress (its queue and its run), and a reset may, so they are given longer
ANSWER_SECONDS = {"delete-actions": 300.0, "reset": 300.0}
ANSWER_DEFAULT = 30.0
REMOVAL_SECONDS = 60.0                      # by when the server is to have begun a removal; with a turn's longest wait
                                            # (`play_admin.LONGEST_WAIT`) it is answered before the page gives up
KEEP_LOOKING = DONE_SECONDS + 3600          # for a command that is nowhere to be seen any more
ID_SECONDS = 86400                          # how old an id may be when it is first used, and
ID_AHEAD = 600                              # how far ahead of this clock
MONTHS_REMEMBERED = 2                       # of the audit log: how far back an id sent again is known
KEEP_CLOSED = 31 * MONTHS_REMEMBERED * 86400
#: the answers that are given before anything is changed; whatever is not here may have come after part of the work
REFUSED = ("turn_in_progress", "no_character", "invalid_destination", "no_such_player", "server_restarted", "expired",
           "character_changed", "event_changed", "not_understood", "left_over")
WARN_EVERY = 60.0                           # seconds between two lines of what goes on failing
#: the answers that say a command was begun and not finished
PARTLY = ("delete_incomplete", "reset_incomplete")
#: the commands that take something away for good and may wait for a player's turn; the server does them one at a time, so
#: the next one waits here
REMOVALS = ("reset", "delete-actions")


class ActionError(Exception):
    """An action that was not taken: an HTTP status and a code the page has words for."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def made_at(op_id: str) -> float:
    """When an id was made (its first 48 bits: milliseconds since the epoch)."""
    return int(op_id[:8] + op_id[9:13], 16) / 1000


def fingerprint(command: dict) -> str:
    """What tells one command from another, without saying a notice's text."""
    return hashlib.sha256(json.dumps(command, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


class Actions:
    def __init__(self, data, audit: Audit, now, *, answer_seconds: dict | None = None, poll: float = 0.1, log=None):
        self.data, self.audit, self.now = data, audit, now
        self.answer_seconds = ANSWER_SECONDS if answer_seconds is None else answer_seconds
        self.poll = poll
        self.log = log or (lambda line: None)
        self.cond = threading.Condition(threading.RLock())
        self.ops: dict[str, dict] = {}
        self.next_prune = 0.0
        self.closing = False
        self.warned = (-WARN_EVERY, 0)              # when the last such line was, and how many were not written since
        self._remember()
        self.thread = threading.Thread(target=self._loop, name="gm-answers", daemon=True)
        self.thread.start()

    def close(self) -> None:
        with self.cond:
            self.closing = True
            self.cond.notify_all()
        self.thread.join(10)

    # -- what earlier runs left

    def _history(self):
        """Older requests still on the server need tracking even when their IDs have expired."""
        pending = set()
        try:
            with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
                for folder in (INBOX, TAKEN, DONE):
                    pending.update(e.name for e in root.listdir(folder) if e.kind == "file" and COMMAND_RE.match(e.name)
                                   and not from_cli(root, f"{folder}/{e.name}"))
        except FileNotFoundError:
            pass
        for entry in self.audit.lines(MONTHS_REMEMBERED):
            if entry and entry.get("event") == "request" and isinstance(entry.get("file"), str):
                pending.discard(entry["file"])
            yield entry
        if pending:
            # Outcomes precede requests in reverse order. Read back only as far again as the last match,
            # rather than keeping every old outcome in memory.
            wanted = set()
            for entry in self.audit.lines(skip=MONTHS_REMEMBERED):
                if entry and entry.get("event") == "request" and isinstance(entry.get("file"), str) and entry["file"] in pending:
                    pending.remove(entry["file"])
                    if isinstance(entry.get("op"), str):
                        wanted.add(entry["op"])
                    yield entry
                    if not pending:
                        break
            if wanted:
                for entry in self.audit.lines(skip=MONTHS_REMEMBERED):
                    if entry and isinstance(entry.get("op"), str) and entry["op"] in wanted:
                        if entry.get("event") == "outcome":
                            yield entry
                        elif entry.get("event") == "request":
                            wanted.remove(entry["op"])
                            if not wanted:
                                break

    def _remember(self) -> None:
        """The actions the audit log knows. One without an outcome is looked for again, as long as an answer may come."""
        for entry in self._history():                              # the newest first: an outcome before its request
            if entry is None or not isinstance(entry.get("op"), str):
                continue
            op = self.ops.setdefault(entry["op"], {"id": entry["op"], "state": None, "code": None})
            if entry.get("event") == "outcome":
                if op["state"] is None:
                    op["state"], op["code"] = entry.get("result"), entry.get("code")
            elif entry.get("event") == "request" and "file" not in op:      # (an older one was never asked: its line could not
                                                                            # be brought to the disk, and the page sent it again)
                op.update(login=entry.get("login"), action=entry.get("action"), target=entry.get("target"),
                          print=entry.get("print"), file=entry.get("file"), at=self._age(entry), recorded=True,
                          until=number(entry.get("until")), bound=entry.get("bound") is True)
        for key in [k for k, op in self.ops.items() if "file" not in op]:
            del self.ops[key]                       # (its request is in a month no longer looked at)
        for op in self.ops.values():
            op["state"] = op["state"] or "unknown"
            op["said_unknown"] = True
            op["open"] = op["state"] == "unknown" and op["code"] is None  # no reply yet; a coded unknown is final

    @staticmethod
    def _age(entry: dict) -> float:
        import calendar
        try:
            return float(calendar.timegm(time.strptime(entry["at"], "%Y-%m-%dT%H:%M:%SZ")))
        except (KeyError, TypeError, ValueError):
            return 0.0

    # -- asking

    def ask(self, op_id, login: str, action: str, target: str | None, reason: str | None, *,
            wait: float = 2.0, character: str | None = None, server: str | None = None, event: str | None = None,
            **args) -> dict:
        """Hand one command to the server, once; what is known of it after at most `wait` seconds. `character`: it is for
        this one of the player's alone. `event`: for this event alone. `server`: it is for this start of the server alone, and for `REMOVAL_SECONDS`."""
        if not isinstance(op_id, str) or not OP_ID_RE.match(op_id):
            raise ActionError(400, "bad_request")
        command = {"command": action, **({"player": target} if target is not None else {}), **args}
        if set(command) - {"command"} != set(COMMANDS[action]):
            raise ValueError("not what the command takes")
        only = {**({} if character is None else {"character": character}), **({} if event is None else {"event": event})}
        mark = fingerprint({**command, **only})
        until = None if server is None else self.now() + REMOVAL_SECONDS
        if until is not None:
            only.update(server=server, until=until)
        if only:
            command["only"] = only
        with self.cond:
            now = self.now()
            if now >= self.next_prune:
                self.next_prune = now + 86400
                self.ops = {key: op for key, op in self.ops.items()
                            if op["open"] or not op["recorded"] or now - op["at"] <= KEEP_CLOSED
                            or (OP_ID_RE.match(key) and now - made_at(key) <= ID_SECONDS)}
            known = self.ops.get(op_id)
            if known is not None:
                if known.get("print") != mark or known.get("login") != login:
                    raise ActionError(409, "op_conflict")
            else:
                if self.closing:
                    raise ActionError(503, "stopping")
                if not -ID_AHEAD <= self.now() - made_at(op_id) <= ID_SECONDS:
                    raise ActionError(409, "op_expired")
                under_way = [op for op in self.ops.values()
                             if op["open"] and (op["state"] == "waiting" or self._maybe_there(op["file"]))]
                if any((op["action"], op["target"]) == (action, target) for op in under_way):
                    raise ActionError(409, "op_in_progress")
                if action in REMOVALS and any(op["action"] in REMOVALS for op in under_way):
                    raise ActionError(409, "removal_in_progress")
                name = f"{int(time.time() * 1000):013d}-{secrets.token_hex(4)}.json"
                try:
                    self.audit.write(event="request", op=op_id, login=login, action=action, target=target,
                                     reason=reason, print=mark, file=name, until=until, bound=True if only else None)
                except AuditError:
                    raise ActionError(503, "audit_unavailable") from None
                known = self.ops[op_id] = {"id": op_id, "login": login, "action": action, "target": target,
                                           "print": mark, "file": name, "at": self.now(), "since": time.monotonic(),
                                           "state": "waiting", "code": None, "open": True, "recorded": True,
                                           "said_unknown": False, "until": until, "bound": bool(only)}
                left = self._leave(name, command)
                if left is False:
                    known["open"] = False
                    self._outcome(known, "not_sent", None)
                elif left is None:
                    self._outcome(known, "unknown", None)
                self.cond.notify_all()
            deadline = time.monotonic() + wait
            while known["state"] == "waiting" and not self.closing:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return self.view(known)

    def _leave(self, name: str, command: dict) -> bool | None:
        """Put the command in the inbox. False only when it is certain that it is not there; None when that cannot be
        seen."""
        try:
            with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
                try:
                    root.makedirs(INBOX)
                    root.write_atomic(f"{INBOX}/{name}", encode(command))
                    return True
                except OSError as failure:
                    self.log(f"a command could not be left for the server: {type(failure).__name__}")
                    try:
                        return self._where(root, name) is not None
                    except OSError:
                        return None
        except OSError as failure:
            self.log(f"the command directory cannot be opened: {type(failure).__name__}")
            return False

    # -- what is known

    def view(self, op: dict) -> dict:
        """An action as the page is told of it."""
        out = {"id": op["id"], "action": op["action"], "target": op["target"], "state": op["state"], "code": op["code"],
               "stage": None, "recorded": op["recorded"], "until": op["until"]}
        if op["state"] in ("waiting", "unknown") and op["open"]:
            out["stage"] = self._stage(op["file"])
        return out

    def get(self, op_id: str, login: str) -> dict:
        with self.cond:
            op = self.ops.get(op_id)
            if op is None or op.get("login") != login:
                raise ActionError(404, "not_found")
            if op["open"] or not op["recorded"]:       # asked for: looked at now, not when the thread comes round to it
                try:
                    self._collect(op)
                except OSError:
                    pass
            return self.view(op)

    @staticmethod
    def _where(root: SaveRoot, name: str) -> str | None:
        """The stage a command is at (`_stage`); the OSError of a look that failed, which is not "nowhere"."""
        for where, stage in ((INBOX, "queued"), (TAKEN, "taken"), (DONE, "answered")):
            try:
                if kind_beneath(root, f"{where}/{name}") is not None:
                    return stage
            except FileNotFoundError:             # (the directory is not there yet)
                pass
        return None

    def _stage(self, name: str) -> str | None:
        """Where the command is: `queued` (the server has not taken it), `taken` (it is at it), `answered` (the answer is
        there to be read), None when nowhere. Looked for in the order it moves in, so one on its way is not missed."""
        try:
            return self._look(name)
        except OSError:
            return None

    def _look(self, name: str) -> str | None:
        """`_where`, with the directory opened for it: the OSError of a look that failed is raised."""
        with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
            return self._where(root, name)

    def _maybe_there(self, name: str) -> bool:
        """Whether a command is somewhere yet; one that cannot be looked for may be."""
        try:
            return self._look(name) is not None
        except OSError:
            return True

    # -- what waits, and taking it back

    def pending(self) -> list[dict]:
        """The commands the server has not answered, the oldest first, whoever gave them."""
        with self.cond:
            out = []
            for op in sorted((op for op in self.ops.values() if op["open"]), key=lambda op: op["at"]):
                said = self.view(op)
                if said["stage"] in ("queued", "taken"):
                    out.append({**said, "login": op["login"], "at": op["at"]})
            return out

    def cancel(self, op_id: str, login: str) -> dict:
        """Take a command out of the inbox again. Withdrawal and the server's rename share a lock, so exactly one gets
        it: a file removed here was not and will not be carried out. Anyone let in may do it, and is recorded first."""
        with self.cond:
            op = self.ops.get(op_id)
            if op is None:
                raise ActionError(404, "not_found")
            if op["state"] == "cancelled":
                return self.view(op)
            if not op["open"]:
                raise ActionError(409, "too_late")
            try:
                stage = self._look(op["file"])
            except OSError as failure:
                self.log(f"a command could not be looked for: {type(failure).__name__}")
                raise ActionError(503, "cancel_failed") from None
            if stage != "queued":                      # taken, or answered; or nowhere, which is neither
                raise ActionError(409, "too_late" if stage else "not_there")
            try:
                self.audit.write(event="cancel", op=op_id, login=login, action=op["action"], target=op["target"])
            except AuditError:
                raise ActionError(503, "audit_unavailable") from None
            try:
                removed = self._take_back(op)         # (False: the server took it between the look and the removal)
            except OSError as failure:
                self.log(f"a command could not be taken back: {type(failure).__name__}")
                raise ActionError(503, "cancel_failed") from None
            if not removed:
                raise ActionError(409, "too_late")
            op["open"] = False
            self._outcome(op, "cancelled", None)
            return self.view(op)

    def _take_back(self, op: dict) -> bool:
        """Remove a command from the inbox; False when it is not there (any more). Of this and the server exactly one gets
        it."""
        try:
            with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
                return take_back(root, op["file"])
        except FileNotFoundError:
            return False

    # -- the answers

    def _loop(self) -> None:
        with self.cond:
            while not self.closing:
                waiting = [op for op in self.ops.values() if op["open"] or not op["recorded"]]
                for op in waiting:
                    try:
                        self._collect(op)
                    except Exception as failure:      # noqa: BLE001 - looked for again
                        self._trouble(failure)
                fresh = any(op["state"] == "waiting" for op in waiting)
                self.cond.wait(self.poll if fresh else 2.0 if any(op["open"] or not op["recorded"] for op in waiting) else None)

    def _patience(self, op: dict) -> float:
        """How long an answer may take. The server carries out one player's commands in their order, so one that comes
        behind a reset or a deletion of theirs waits as long as that may, and is no less certain for it. Once longer, never
        shorter again: when the one before is answered, this one is only then begun."""
        actions = [op["action"], *(other["action"] for other in self.ops.values() if other["open"] and other is not op
                                   and other["action"] in REMOVALS and other["target"] == op["target"] is not None)]
        op["patience"] = max(op.get("patience", 0.0), *(self.answer_seconds.get(action, ANSWER_DEFAULT) for action in actions))
        return op["patience"]

    def _trouble(self, failure: Exception) -> None:
        """One line a minute, with how many there were: a disk that goes on failing is looked at ten times a second."""
        since, count = self.warned
        if time.monotonic() - since < WARN_EVERY:
            self.warned = since, count + 1
            return
        self.warned = time.monotonic(), 0
        self.log(f"an answer could not be looked at: {type(failure).__name__}" + (f" ({count} more since the last such line)" if count else ""))

    def _collect(self, op: dict) -> None:
        """(holding the lock) Take the answer when it is there; say `unknown` once when it is long in coming, or when the time
        of a removal is over and it can be neither seen nor taken back."""
        if not op["recorded"]:
            if self._outcome(op, op["state"], op["code"]) and op.get("answered"):
                try:
                    with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
                        root.remove(f"{DONE}/{op['file']}")
                except OSError:                     # recorded; the server also removes old answers
                    pass
        if not op["open"]:
            return
        try:
            if self._answered(op):
                return
        except OSError as failure:
            self._trouble(failure)
        back = False
        if op["until"] is not None and self.now() > op["until"]:
            try:
                back = self._take_back(op)
            except OSError as failure:            # (the server does not begin it any more, but nobody can say it never did)
                self._trouble(failure)
        if back:
            op["open"] = False                    # (the server would not have begun it any more)
            self._outcome(op, "refused", "expired")
        elif op["state"] == "waiting" and time.monotonic() - op["since"] >= self._patience(op):
            self._outcome(op, "unknown", None)
        elif self.now() - op["at"] >= KEEP_LOOKING and not self._maybe_there(op["file"]):
            op["open"] = False                    # (one still in the inbox is waited for, however long the server is down)

    def _answered(self, op: dict) -> bool:
        """(holding the lock) Take the answer, when it is there."""
        name = op["file"]
        with SaveRoot.open(self.data) as data, data.sub(PLAY_DIR) as root:
            if root.kind(f"{DONE}/{name}") == "file":
                raw = root.read_bytes(f"{DONE}/{name}", limit=MAX_FILE_BYTES)
                state, code = self._judge(op["action"], raw, op["bound"])
                op["open"] = False
                op["answered"] = True
                if self._outcome(op, state, code):
                    try:                               # recorded first: an answer is never lost between the two
                        root.remove(f"{DONE}/{name}")
                    except OSError:                    # the server removes it after a day
                        pass
                return True
        return False

    @staticmethod
    def _judge(action: str, raw: bytes, bound: bool = False) -> tuple[str, str | None]:
        """(state, code) of an answer; `bound`: of a command that said what it was for. Only a code of it is kept: its words are the server's, for the command line. A
        `refused` is said of the codes known to come before anything is changed, and of no other: a disk that failed, or
        a world that must be opened again, may be found half way."""
        try:
            answer = json.loads(raw.decode("utf-8"))
            if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
                raise ValueError("not an answer")
        except (UnicodeDecodeError, ValueError, RecursionError):
            return "unknown", "answer_unreadable"
        if answer["ok"]:
            if bound and answer.get("bound") is not True:
                return "done", "not_checked"
            result = answer.get("result")
            if action == "delete-actions" and isinstance(result, dict) and result.get("unattributed"):
                return "done", "unattributed"
            return "done", None
        said = str(answer.get("error") or "")
        if said.startswith("interrupted:"):
            return "unknown", "interrupted"
        if said.startswith("no such player"):
            return "refused", "no_such_player"
        if said.startswith("not started:"):       # a removal refused before it was begun, or one that waited its turn
            return "refused", "not_started"
        found = CODE_RE.match(said)
        code = found.group(1) if found else "other"
        if code in PARTLY:
            return "incomplete", code
        if code in REFUSED:
            return "refused", code
        return "unknown", "maybe_half" if action in REMOVALS else code

    def _outcome(self, op: dict, state: str, code: str | None) -> bool:
        """(holding the lock) What became of an action: told, and recorded. False when it could not be recorded (the page
        is told that too)."""
        op["state"], op["code"] = state, code
        try:
            self.audit.write(event="outcome", op=op["id"], login=op["login"], action=op["action"], target=op["target"],
                             result=state, code=code)
            op["recorded"] = True
        except AuditError as failure:
            if not op["recorded"]:
                return False
            op["recorded"] = False
            self.log(f"what became of an action could not be recorded: {failure}")
        self.cond.notify_all()
        return op["recorded"]
