"""Operating the play API: `seed-server play admin <command> ...` (RFC-0004 §4), and the one-server lock.

    seed-server play admin --data DATA reset PLAYER           the player's character goes, with their turns (not their support
                                                              conversation: delete-actions first, then reset); they may
                                                              create one again
    seed-server play admin --data DATA notice TEXT            an operator's notice in the announcements
    seed-server play admin --data DATA pause | resume         new turns, moves and characters are refused (503
                                                              world_paused) or taken again
    seed-server play admin --data DATA move PLAYER ZONE       put a player in a zone
    seed-server play admin --data DATA world                  the day, the hour and the weather of every zone, and the events
    seed-server play admin --data DATA event-start EVENT      begin an event of the pack now
    seed-server play admin --data DATA event-stop             stop the event that is on: it closes, or is over at once
    seed-server play admin --data DATA weather ZONE DAY ID    give a day of the world a weather (DAY: its number, today, or +N;
                                                              ID: -, to take it back)
    seed-server play admin --data DATA delete-actions PLAYER  a player's request to delete their data: turn records,
                                                              support conversation, their set-aside copies,
                                                              dialogue history, NPC memories
    seed-server play admin --data DATA revoke-sessions PLAYER every session of the player ends (401)
    seed-server play admin --data DATA players                who is there (player id, character name, Discord id)
    seed-server play admin --data DATA consenting             the player ids whose data may be collected (RFC-0004
                                                              §2.18: their last answer was yes, to the current notice)
    seed-server play admin --data DATA unfinished             the deletions, resets and characters made that were begun and
                                                              are not done, with the step and the error each stopped at.
                                                              Exit status 0 only when it is known that there are none, 4
                                                              when there are; 1 when it cannot be read or is not whole,
                                                              2 with `--wait 0`, 3 when it cannot be told now (no answer
                                                              came, or the world is being opened again). With no server running it reads
                                                              players.json and the world's player files itself: before a
                                                              step back to an earlier version, say, which would not go on
                                                              with them

PLAYER is a player id (`p_...`), `discord:<Discord user id>` or `name:<character name>`.

After a manual rollback, `seed-server --after-restore TIME` drops the commands put back with the backup (never carried
out), ends every session and does again each deletion and reset `play.erasure_log` noted since TIME, before listening.

A command is a file the CLI writes below `<data>/play/admin/inbox/` (the same data directory the server uses, by the same
user). The server that holds the data directory (`<data>/play/server.lock`) carries the commands out within a second,
oldest first: it first moves each one to `admin/taken/` (one it cannot move is not carried out), then carries it out,
writes the answer below `admin/done/` and removes it. A `reset` or `delete-actions` waits for the player's turn in progress
(LONGEST_WAIT at most, with the default timeouts), so those are carried out on a thread of their own, one after another,
and what comes meanwhile does not wait for them, but for a command about a player one of them is about: a player's
commands are carried out in their order. A command a stop left in `admin/taken/` is answered as interrupted
at the next start, never carried out again. The CLI waits for the answer (`--wait` seconds). With no server
running, a command waits in the inbox and is carried out when the server starts (`--wait 0` returns at once); but not a
`reset` or `delete-actions`, which cannot be undone: whoever plays there by then may be another character than was meant. The
CLI refuses those then, unless told `--when-started` (`"when_started": true` in the file), takes one back that a stopping
server did not take any more, and a start refuses (`left_over`) one it finds without that word, whoever left it: what is
there when the inbox is first listed is that, in whichever round it is reached. The server
keeps its records in memory and writes them through, so nothing else ever edits them: this is the only way in.

A command may say what it was given for (`only`, beside its arguments; the CLI gives none), and the answer of one that did
and was carried out says that this was looked at (`"bound": true`: a server of before it passes over `only`):

    {"command": "reset", "player": "p_...", "only": {"server": ID, "until": TIME, "character": MARK}}

`server` is the start of the server that is to carry it out, by the name it has in `admin/server.json` while it takes
commands (another one at every start; the file goes at a stop); `until` the time (seconds since the epoch) by which it is
to be begun; `character` which character the player had, if any (`character_mark`). Each is judged when the command is
begun, the player held still, and any that does not hold refuses it with nothing changed: `server_restarted`, `expired`,
`character_changed`, `event_changed` (of an `event-stop`, whose `event` says which event it is to stop: `event_mark`), or `not_understood` for one this server does not know. So what a person confirmed on a page a minute
ago is done to that character, by the server they saw, soon, or not at all.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import heapq
import itertools
import json
import math
import os
import re
import secrets
import sys
import threading
import time

from theseed.core.errors import BudgetSpent
from theseed.fs import PackRoot, SaveRoot
from theseed.fs.access import _scan_beneath
from theseed.fs.saves import LOCK_TIMEOUT, _try_lock

from .play_store import PLAY_DIR, MAX_FILE_BYTES, Files, StoreError, encode, patiently

INBOX = "admin/inbox"
TAKEN = "admin/taken"                   # a command being carried out: claimed from the inbox first, never run twice
DONE = "admin/done"
SERVER = "admin/server.json"            # {"server": ID}: which start of a server takes the commands now
LOCK_NAME = "server.lock"
COMMAND_RE = re.compile(r"\A[0-9]{13}-[0-9a-f]{8}\.json\Z")
MAX_COMMANDS = 64                       # carried out per tick
WAITING = ("reset", "delete-actions")   # commands that wait for a turn to end: carried out on the thread of their own
LEFT_OVER = ("left_over: the command was there before this server started, and does not say that it is meant for a start: "
             "nothing was done. Give it again now that the server runs (or with --when-started while none does)")
LONGEST_WAIT = 220                      # seconds one of them may wait: a turn's queue and run timeouts by default, and 10
CLI_WAIT = 300.0                        # so the CLI waits longer than that for an answer
NOT_STARTED = "not started: the server is stopping; give it again once it runs"
LONGEST_UNTIL = 600.0                   # how far ahead `until` may be: a command is given for now, not for some day
ONLY = ("server", "until", "character", "event")
DONE_SECONDS = 86400                    # an answer nobody collected is removed this long after it was written
COMMANDS = {"reset": ("player",), "notice": ("text",), "pause": (), "resume": (), "move": ("player", "zone"),
            "delete-actions": ("player",), "revoke-sessions": ("player",), "players": (), "consenting": (), "unfinished": (),
            "world": (), "weather": ("zone", "day", "weather"), "event-start": ("event",), "event-stop": ()}


def character_mark(player_id: str, rec: dict) -> str:
    """Which character a player has, told from their record of players.json: an opaque value, another one for a character
    made anew (of the same name too) and for none. What tells them apart is the random value the record or its character
    keeps for the player's view, or, for one of before that was kept, when it was made."""
    character = rec.get("character")
    if isinstance(rec.get("view"), str):
        of = ["record", rec["view"]]
    elif character is None:
        of = ["none"]
    elif isinstance(character.get("view"), str):
        of = ["character", character["view"]]
    else:
        of = ["made", character.get("created_at"), character.get("name")]
    return hashlib.sha256(json.dumps([player_id, *of], ensure_ascii=False).encode("utf-8", "replace")).hexdigest()[:32]


def event_mark(zone_id: str, event: dict) -> str:
    """Which event is on, told from what the world keeps of it (`living.event`): an opaque value, another one for another event, for the same
    one begun again, in the same minute too (`run` counts them, and is saved), and for one a host has stopped since, for a second stop ends
    what the first left to close."""
    of = ["event", zone_id, event["id"], event["run"], bool(event.get("stopped"))]
    return hashlib.sha256(json.dumps(of, ensure_ascii=False).encode("utf-8", "replace")).hexdigest()[:32]


class ServerLock:
    """An exclusive lock on `<data>/play/server.lock`, held for the server's life (released by the OS when the process
    ends): a second server on the same data directory is refused at its start."""

    def __init__(self, root: SaveRoot):
        self.handle = root.lock(LOCK_NAME, timeout=0)
        self.handle.__enter__()

    def release(self) -> None:
        if self.handle is not None:
            self.handle.__exit__(None, None, None)
            self.handle = None


def hold_server_lock(root: SaveRoot) -> ServerLock:
    """Take the one-server lock of a play directory (`root`: `<data>/play`); StoreError when another process holds it."""
    try:
        return ServerLock(root)
    except TimeoutError:
        raise StoreError(f"another server already serves this data directory (<data>/{PLAY_DIR}/{LOCK_NAME} is "
                         "held): stop it first") from None


def _server_holds(root: SaveRoot) -> bool:
    """Whether a server holds the play directory now; OSError when that cannot be told."""
    try:
        lock = hold_server_lock(root)
    except StoreError:
        return True
    lock.release()
    return False


def server_running(root: SaveRoot) -> bool:
    """`_server_holds`, what cannot be told taken for no."""
    try:
        if isinstance(root, SaveRoot):
            return _server_holds(root)
        with SaveRoot.open(root.path) as directory:
            return _server_holds(directory)
    except OSError:
        return False


def drop_commands(root: SaveRoot) -> int:
    """Remove every command waiting in the inbox or claimed in `taken/` (`root`: `<data>/play`), unread: after a manual
    rollback (`seed-server --after-restore`, RFC-0004 §2.5) the directory put back may hold commands not yet taken when
    the backup was made, and none of them is carried out. Returns how many went; OSError when one cannot be removed, or
    when either directory cannot be read (`patiently`; only one that is not there holds none: `SaveRoot.kind` and
    `listdir` say the same of both). The start then stops: nothing put back is ever carried out."""
    files, gone = Files(root), 0
    for rel in (INBOX, TAKEN):
        entries = patiently(lambda rel=rel: [] if files.there(rel) is None else PackRoot.listdir(root, rel, limit=65536))
        for entry in entries:
            if entry.kind == "file":
                root.remove(f"{rel}/{entry.name}")
                gone += 1
    return gone


@contextlib.contextmanager
def _inbox_lock(root: SaveRoot, *, timeout: float = LOCK_TIMEOUT):
    """Serialize only the rename and the removal. On POSIX the console cannot write outside inbox/ and done/:
    lock the inbox directory itself, released on close. Windows locks a byte of a separate file."""
    if root.fd is None:
        with root.lock("admin/inbox.lock", timeout=timeout):
            yield
        return
    with root.sub(INBOX) as inbox:
        deadline = time.monotonic() + timeout
        while not _try_lock(inbox.fd):
            if time.monotonic() >= deadline:
                raise TimeoutError("the inbox is busy")
            time.sleep(0.01)
        yield


def from_cli(root: SaveRoot, path: str) -> bool:
    """Only new CLI records have this prefix. Unknown or unreadable records still need an audit lookup."""
    prefix = b'{"source":"cli",'
    try:
        with root.opened_alone(path) as f:
            return f.read(len(prefix)) == prefix
    except OSError:
        return False


def take_back(root: SaveRoot, name: str) -> bool:
    """Withdraw a command before it is claimed. A removal by handle could otherwise follow a rename into taken/."""
    with _inbox_lock(root):
        return root.remove(f"{INBOX}/{name}")


class Inbox:
    """The server's side of the operator commands."""

    def _names(self, rel: str) -> list[str]:
        if rel == TAKEN or rel == INBOX and self.earlier is None:
            try:
                return [e.name for e in self.root.listdir(rel, limit=4096) if e.kind == "file" and COMMAND_RE.match(e.name)]
            except BudgetSpent:
                pass                              # collect only command names from a large start snapshot
        if self.root.look(rel) is None:
            return []

        def collect(entries):
            names = (name for name, kind in entries if kind == "file" and COMMAND_RE.match(name))
            if rel == DONE:
                cutoff = time.time() - DONE_SECONDS
                expired = (name for name in names if self._expired(name, cutoff))
                return list(itertools.islice(expired, 8192))
            if rel == INBOX and self.earlier is not None:
                return heapq.nsmallest(MAX_COMMANDS, names)
            return sorted(names)                 # first snapshot: which ones predate this start

        return _scan_beneath(self.root, rel, None, collect)

    def _expired(self, name: str, cutoff: float) -> bool:
        try:
            return os.stat(self.root.path / DONE / name, follow_symlinks=False).st_mtime < cutoff
        except OSError:
            return False

    def __init__(self, root: SaveRoot):
        self.root = root
        self.server = secrets.token_hex(16)       # the name of this start
        self.named: bool | None = None            # whether SERVER says it; None: a write of it has not been tried
        #: the commands a stop left claimed that are not answered yet; None until `taken/` could be listed: nothing is claimed
        #: before, for it would be taken for one of them
        self.interrupted: list[str] | None = None
        self.blocked: str | None = None
        self.said: set[str] = set()               # what failed and is tried again was said once: a listing ("") or an answer
        #: the commands that were there when this start first listed the inbox, and that it has not come to yet; None until
        #: then: nothing is carried out before it is known what was there
        self.earlier: set[str] | None = None
        self.lock = threading.Lock()              # guards the three below (a leaf: nothing is taken while holding it)
        self.unreleased: set[str] = set()        # claims left behind when answering a command failed
        self.queue: list[tuple[str, dict, str | None]] = []     # (file name, command, player id) waiting for `_work`, oldest first
        self.thread: threading.Thread | None = None            # carries them out, while there are any

    def _say_name(self, service) -> None:
        """Write SERVER, once; while that fails no command can be given for this start, and the ones that are not are taken
        as ever."""
        if self.named or service.closing:
            return
        try:
            self.root.makedirs("admin")
            self.root.write_atomic(SERVER, encode({"server": self.server}))
            self.named = True
        except OSError as failure:
            if self.named is None:
                service.log(f"<data>/{PLAY_DIR}/{SERVER} could not be written: {type(failure).__name__} (tried again)")
            self.named = False

    def close(self) -> None:
        """At a stop, once the work is over: nobody gives this start a command any more. A name that stays (a stop that did
        not come this far) is no harm: the next start refuses what was given for it."""
        if self.named:
            self.named = False
            try:
                self.root.remove(SERVER)
            except OSError:
                pass

    def working(self) -> bool:
        """Whether a command is being carried out, or waits, on the thread of its own (a stop waits for its end)."""
        with self.lock:
            return self.thread is not None

    def _after_others(self, service, name: str, command: dict) -> bool:
        """Leave a command to the thread when it is one of WAITING, or about a player whose command waits there already.
        False: it is for the caller to carry out now (also when no thread can be started)."""
        try:
            whose = service.find_player(command["player"]) if "player" in COMMANDS.get(command.get("command"), ()) else None
        except (KeyError, TypeError, AttributeError):
            whose = None                          # no such player: refused when it is carried out
        with self.lock:
            if whose is None or command["command"] not in WAITING and all(pid != whose for _, _, pid in self.queue):
                return False
            # by the id it was found to be: a name may be somebody else's by the time it is carried out
            self.queue.append((name, dict(command, player=whose), whose))
            if self.thread is None:
                thread = threading.Thread(target=self._work, args=(service,), name="seed-play-commands", daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    self.queue.pop()
                    return False
                self.thread = thread
            return True

    def _work(self, service) -> None:
        """The thread: the commands of `queue`, one after another (each stays there until it is answered, so the next one
        about its player comes behind it). Once the server stops, those not begun are answered so."""
        while True:
            with self.lock:
                if not self.queue:
                    self.thread = None
                    return
                name, command, _ = self.queue[0]
            try:
                if service.closing:
                    self._answer(service, name, {"ok": False, "error": NOT_STARTED})
                else:
                    self._carry_out(service, name, command)
            except Exception as failure:          # noqa: BLE001 - the ones behind it are carried out all the same
                service.log(f"an operator command failed: {type(failure).__name__}")
            finally:
                with self.lock:
                    self.queue.pop(0)

    def _carry_out(self, service, name: str, command) -> None:
        try:
            if not isinstance(command, dict):
                raise ValueError("not an object")
            answer = {"ok": True, "result": execute(service, command), **({"bound": True} if "only" in command else {})}
        except Exception as failure:              # noqa: BLE001 - the answer says what was wrong
            answer = {"ok": False, "error": _why(failure)}
        self._answer(service, name, answer)
        service.log(f"an operator command was carried out: {answer.get('ok') and 'ok' or 'refused'}")

    def _answer(self, service, name: str, answer: dict) -> bool:
        """Write the answer and let go of the claim; whether it is written. Without its answer a command stays claimed, and is
        answered as interrupted by the next start: never passed over in silence, nor run again."""
        try:
            self.root.makedirs(DONE)
            if from_cli(self.root, f"{TAKEN}/{name}"):
                answer = {"source": "cli", **answer}
            self.root.write_atomic(f"{DONE}/{name}", encode(answer))
        except OSError as failure:
            with self.lock:
                self.unreleased.add(name)
            if name not in self.said:
                self.said.add(name)
                service.log(f"an operator command's answer could not be written: {type(failure).__name__}")
            return False
        self.said.discard(name)
        try:
            self.root.remove(f"{TAKEN}/{name}")
        except OSError as failure:                # it stays claimed: answered as interrupted at a start, never run
            with self.lock:
                self.unreleased.add(name)
            service.log(f"an operator command could not be removed: {type(failure).__name__}")
        else:
            with self.lock:
                self.unreleased.discard(name)
        return True

    def _interrupted(self, service, name: str) -> bool:
        """Answer a command a stop left claimed; whether that is done. One that has its answer already was carried out, and only
        the claim of it was left: the answer stays what it is. (One that cannot be read may be one: looked at again.)"""
        try:
            try:
                held = json.loads(self.root.read_bytes(f"{DONE}/{name}", limit=MAX_FILE_BYTES).decode("utf-8"))
            except (FileNotFoundError, ValueError, RecursionError):
                held = None
            if isinstance(held, dict) and isinstance(held.get("ok"), bool):
                self.root.remove(f"{TAKEN}/{name}")
                with self.lock:
                    self.unreleased.discard(name)
                return True
        except OSError as failure:
            if name not in self.said:
                self.said.add(name)
                service.log(f"whether an operator command was answered could not be read: {type(failure).__name__} (tried again)")
            return False
        return self._answer(service, name, {
            "ok": False, "error": "interrupted: the server stopped while carrying it out, or could not write its answer; check what "
                                  "it did, then give it again"})

    def _listed(self, service, rel: str) -> list[str] | None:
        """`_names`; None when it cannot be told what is there: said once, and tried again by the next round."""
        try:
            names = self._names(rel)
        except OSError as failure:
            if (self.interrupted is None or self.earlier is None) and "" not in self.said:
                self.said.add("")
                service.log(f"the operator commands could not be listed at the start: {type(failure).__name__} (tried again; none "
                            "is carried out before)")
            return None
        self.said.discard("")
        return names

    def run(self, service, *, waiting_apart: bool = True) -> None:
        """Carry out the waiting commands, oldest first (at most MAX_COMMANDS a call), writing each answer to `done/`; one
        that may wait for a turn is left to the thread of its own (`_after_others`), unless not `waiting_apart`: a start,
        before anybody can send a turn, carries all of them out here, but for a removal nobody meant for it (LEFT_OVER).
        Each is claimed (moved to `taken/`) before it is carried out, so none is ever carried out twice, a stop or a
        file that cannot be removed included; what a stop left claimed is answered as interrupted, by the first run that can
        list it, before anything else is claimed. A command
        that cannot be read is answered as refused. Old answers nobody collected are removed."""
        if self.interrupted is None:
            self.interrupted = self._listed(service, TAKEN)
            if self.interrupted is None:
                return
        self.interrupted = [name for name in self.interrupted if not self._interrupted(service, name)]
        self._say_name(service)
        names = self._listed(service, INBOX)
        if names is None:
            return
        if self.earlier is None:
            self.earlier = set(names)
        if not names or self.blocked != names[0]:
            self.blocked = None
        for name in names[:MAX_COMMANDS]:
            locking = False
            try:
                self.root.makedirs(TAKEN)
                locking = True
                with _inbox_lock(self.root, timeout=0):
                    locking = False
                    try:
                        os.replace(self.root.path / INBOX / name, self.root.path / TAKEN / name)
                    except FileNotFoundError:
                        if self.root.look(f"{INBOX}/{name}") is None:
                            continue                    # withdrawn
                        raise
            except OSError as failure:
                if locking and isinstance(failure, TimeoutError):
                    return                              # a withdrawal holds the lock
                if self.blocked != name:
                    self.blocked = name
                    service.log(f"an operator command could not be taken from the inbox: {name} ({type(failure).__name__}); "
                                "queue blocked, retrying in order")
                return
            self.blocked = None
            earlier = name in self.earlier
            self.earlier.discard(name)
            try:
                raw = self.root.read_bytes(f"{TAKEN}/{name}", limit=64 * 1024)
                command = json.loads(raw.decode("utf-8"))
            except Exception as failure:          # noqa: BLE001 - the answer says what was wrong
                self._answer(service, name, {"ok": False, "error": _why(failure)})
                service.log("an operator command was carried out: refused")
                continue
            if earlier and _left_over(command):     # (whoever left it may be gone: the log says which, by its file and no player)
                self._answer(service, name, {"ok": False, "error": LEFT_OVER})
                service.log(f"an operator command was refused: {command['command']} ({name}) was left before this start and is not "
                            "said to be meant for one; nothing was done: give it again")
                continue
            if not (waiting_apart and isinstance(command, dict) and self._after_others(service, name, command)):
                self._carry_out(service, name, command)
        for name in self._listed(service, DONE) or ():
            try:
                self.root.remove(f"{DONE}/{name}")
            except OSError:
                pass


def _left_over(command) -> bool:
    """(of a command a start finds) Whether it is a removal that does not say that it is for a start, nor for which start of
    the server it was (`only`'s `server`, which refuses it by itself)."""
    if not isinstance(command, dict) or command.get("command") not in WAITING:
        return False
    only = command.get("only")
    return command.get("when_started") is not True and not (isinstance(only, dict) and "server" in only)


def _why(failure: BaseException) -> str:
    from .play import NotStarted, PlayError
    if isinstance(failure, NotStarted):
        return f"not started: {failure.message}"
    if isinstance(failure, PlayError):
        return f"{failure.code}: {failure.message}"
    if isinstance(failure, KeyError):
        return "no such player (give p_<id>, discord:<user id> or name:<character name>)"
    if isinstance(failure, (ValueError, StoreError)):
        return str(failure)
    return type(failure).__name__


def _still(service, command: dict, player: str | None):
    """What refuses a command that says what it was given for (`only`), with nothing done, when that does not hold any
    more: to be called where the command begins, with the service lock held. None for one that says nothing."""
    if "only" not in command:
        return None
    only, good = command["only"], {"server": lambda v: isinstance(v, str), "character": lambda v: isinstance(v, str)
                                   and player is not None, "until": lambda v: isinstance(v, (int, float))
                                   and not isinstance(v, bool) and math.isfinite(v),
                                   "event": lambda v: isinstance(v, str) and command["command"] == "event-stop"}
    if not isinstance(only, dict) or not only or set(only) - set(ONLY) or not all(good[k](v) for k, v in only.items()):
        raise ValueError(f"not_understood: `only` holds {', '.join(ONLY)} (each of the command it is about), and nothing else")

    def still() -> None:
        if "server" in only and only["server"] != service.inbox.server:
            raise ValueError("server_restarted: the command was given for an earlier start of the server; nothing was done")
        if "until" in only and not 0 <= only["until"] - service.now() <= LONGEST_UNTIL:
            raise ValueError("expired: the command was not begun in its time; nothing was done")
        if "character" in only and only["character"] != character_mark(player, service.players[player]):
            raise ValueError("character_changed: the player has another character than the command was given for, or none; "
                             "nothing was done")
    return still


def execute(service, command: dict):
    """One operator command on a running PlayService (what `Inbox.run` and the tests call)."""
    name = command.get("command")
    if name not in COMMANDS:
        raise ValueError(f"unknown command {name!r} (known: {', '.join(sorted(COMMANDS))})")
    args = {k: command.get(k) for k in COMMANDS[name]}
    for key, value in args.items():
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} needs {key}")
    if "player" in args:
        args["player"] = service.find_player(args["player"])
    still = _still(service, command, args.get("player"))
    if still is not None and name not in ("reset", "delete-actions", "move"):      # (those ask it once they hold the player)
        with service.lock:
            still()
    if name == "reset":
        service.reset_character(args["player"], still)
        return {"player": args["player"]}
    if name == "notice":
        return {"id": service.post_notice(args["text"])["id"]}
    if name in ("pause", "resume"):
        service.pause(name == "pause")
        return {"paused": name == "pause"}
    if name == "move":
        service.move_player(args["player"], args["zone"], still)
        return {"player": args["player"], "zone": args["zone"]}
    if name == "delete-actions":
        return dict(service.delete_actions(args["player"], still), player=args["player"])
    if name == "revoke-sessions":
        return {"player": args["player"], "sessions": service.revoke_sessions(args["player"])}
    if name == "consenting":
        return service.consenting_players()
    if name == "world":
        return service.world_now()
    if name == "event-start":
        return service.start_event(args["event"])
    if name == "event-stop":
        # (`only`'s event is compared by the world in the change that stops it: here another could begin between the two)
        return service.stop_event((command.get("only") or {}).get("event"))
    if name == "weather":
        return service.give_weather(args["zone"], args["day"], None if args["weather"] == "-" else args["weather"])
    if name == "unfinished":
        return service.unfinished_work()
    with service.lock:
        return {"players": [{"player_id": pid, "discord_id": rec.get("discord_id"),
                             "character": (rec.get("character") or {}).get("name"), "member": rec.get("member")}
                            for pid, rec in sorted(service.players.items())]}


# --------------------------------------------------------------------------- the command line

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seed-server play admin",
        description="Operate the play API of a seed-server: the command is handed to the server that serves the data "
                    "directory (carried out within a second), or waits until one starts (a reset or delete-actions only "
                    "with --when-started). PLAYER is a player id "
                    "(p_...), discord:<Discord user id> or name:<character name>.",
        epilog="Run it as the server's user, with the same --data the server has. Exit status: 0 carried out, 1 "
               "refused (the reason is printed), 2 a usage error, 3 queued but not answered within --wait seconds. Of "
               "`unfinished`: 0 nothing is unfinished, and that is known; 4 something is; 1 it cannot be read, or is not "
               "whole; 3 it cannot be told now (no answer came in time, and nothing is left in the queue, or the world is being opened again); 2 also for --wait 0, for it is an answer that is asked for.")
    parser.add_argument("--data", required=True, help="the server's data directory (the one --data of seed-server)")
    parser.add_argument("--wait", type=float, default=CLI_WAIT,
                        help=f"seconds to wait for the server's answer (default {CLI_WAIT:.0f}: a reset or delete-actions "
                             "waits for the player's turn to end first, others are answered within a second; 0 queues "
                             "and returns, which `unfinished` does not take)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    def removal(name: str, text: str) -> None:
        p = sub.add_parser(name, help=text, description=text)
        p.add_argument("player", help="p_<id>, discord:<user id> or name:<character name>")
        p.add_argument("--when-started", action="store_true",
                       help="with no server running: leave it for the next start all the same (it cannot be undone, and is "
                            "done to whoever that player is by then); without this it is refused")

    removal("reset", "remove a player's character and turns (they may create a new one; their world flags go). Their support "
                     "conversation stays: for a player who asks for everything to go, give delete-actions first and "
                     "reset once it is done")
    p = sub.add_parser("notice", help="post an operator notice to the announcements (one line, 1 to 1000 characters)")
    p.add_argument("text", help="the notice")
    sub.add_parser("pause", help="refuse new turns, moves and characters (503 world_paused) until resume; turns in progress finish; kept "
                                 "across a restart")
    sub.add_parser("resume", help="take what a pause refuses again")
    p = sub.add_parser("move", help="put a player in a zone (any zone of the pack; their travel gate learns it)")
    p.add_argument("player", help="p_<id>, discord:<user id> or name:<character name>")
    p.add_argument("zone", help="a zone id of the pack")
    removal("delete-actions", "a player's request to delete their data: their turn records (actions and results), "
                              "their support conversation, the copies of either a start set aside, their dialogue "
                              "history and every NPC memory recorded for them; their character and what the world "
                              "committed stay. A step that cannot be done is refused (delete_incomplete): give it again")
    p = sub.add_parser("revoke-sessions", help="end every session of a player (they sign in again)")
    p.add_argument("player", help="p_<id>, discord:<user id> or name:<character name>")
    sub.add_parser("players", help="list the players: id, Discord user id, character name, membership")
    sub.add_parser("world", help="the day of the world, the hour and the weather of every zone, the event that is on and "
                                  "every event of the pack. Read only")
    p = sub.add_parser("event-start", help="begin an event of the pack now, for everybody, whatever it waits for by itself")
    p.add_argument("event", help="the id of the event (`world` lists them), or <zone id>/<event id>")
    sub.add_parser("event-stop", help="stop the event that is on, whatever stage it is at: it goes to its closing stage, or, where it "
                                      "has none or is there already, is over at once")
    p = sub.add_parser("weather", help="give a day of the world a weather, for everybody: it goes over the zone's own")
    p.add_argument("zone", help="a zone id of the pack")
    p.add_argument("day", help="the number of the day (`world` says which it is), today, or +N for N days from now")
    p.add_argument("weather", help="the id of a weather of the zone (its weather_cycle, its special_weather), or - to take back what "
                                   "was given")
    sub.add_parser("consenting", help="list the player ids whose data may be collected to improve the world (their "
                                      "last answer was yes, to the current play.consent.version); none while "
                                      "play.consent is off. Read only")
    text = ("list the deletions, resets and characters made that were begun and are not done: the player id, the step and the error "
            "each stopped at. Exit status 0 only when it is known that there are none, 4 when there are, 1 when it cannot be read "
            "or is not whole, 3 when it cannot be told now (no answer came, or the world is being opened again), 2 with --wait 0. With no server running players.json and the world's player files are read. "
            "Read only")
    sub.add_parser("unfinished", help=text, description=text)
    return parser


def _print_answer(result, out) -> None:
    text = json.dumps(result, ensure_ascii=False, indent=2)
    encoding = getattr(out, "encoding", None)
    if encoding and encoding != "utf-8":
        try:
            text.encode(encoding)
        except UnicodeEncodeError:
            text = json.dumps(result, indent=2)
    print(text, file=out)


def _unfinished(root: SaveRoot, wait: float, out, err) -> int:
    """`unfinished`: the answer of the server that runs, or, with none, what the files say. Whoever steps back to an earlier version
    goes by its exit status, so 0 is said of nothing but an answer that there are none."""
    from .play import PlayError, unfinished_on_disk

    def told(found) -> int:
        if not isinstance(found, dict) or not isinstance(found.get("unfinished"), list):
            print("seed-server play admin: the server's answer is not one to this", file=err)
            return 1
        _print_answer(found, out)
        return 4 if found["unfinished"] else 0

    def not_known(why: str) -> int:
        print(f"{why}: whether anything is unfinished is not known. Ask again", file=err)
        return 3
    try:
        if _server_holds(root):
            root.makedirs(INBOX)
            name = f"{int(time.time() * 1000):013d}-{secrets.token_hex(4)}.json"
            root.write_atomic(f"{INBOX}/{name}", encode({"source": "cli", "command": "unfinished"}))
            deadline, runs = time.monotonic() + wait, True
            while runs and time.monotonic() < deadline:
                if root.kind(f"{DONE}/{name}") == "file":
                    answer = json.loads(root.read_bytes(f"{DONE}/{name}", limit=MAX_FILE_BYTES).decode("utf-8"))
                    root.remove(f"{DONE}/{name}")
                    if isinstance(answer, dict) and answer.get("ok") is True:
                        return told(answer.get("result"))
                    said = str(answer.get("error")) if isinstance(answer, dict) else "no answer"
                    print(f"refused: {said}", file=err)
                    return 3 if said.startswith("not_known:") else 1
                time.sleep(0.1)
                runs = _server_holds(root)
            try:
                take_back(root, name)                 # (an answer to it that comes yet is nobody's: it goes in a day)
            except TimeoutError:
                return not_known("the inbox is busy")
            if runs:
                return not_known("the server did not answer in that time")
        found = {"unfinished": unfinished_on_disk(Files(root), report_recovery=True)}
        if _server_holds(root):
            return not_known("a server started while the files were read")
        return told(found)
    except PlayError as failure:
        return not_known(failure.message)
    except (StoreError, ValueError) as failure:
        print(f"seed-server play admin: {failure}", file=err)
    except OSError as failure:
        print(f"seed-server play admin: it cannot be read: {type(failure).__name__}", file=err)
    return 1


def main(argv: list[str] | None = None, out=None, err=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    if not math.isfinite(args.wait) or args.wait < 0:
        print("seed-server play admin: --wait is a number of seconds, 0 or more", file=err)
        return 2
    if args.command == "unfinished" and args.wait == 0:
        print("seed-server play admin: --wait 0 asks for no answer, and `unfinished` is nothing but one: leave it out, or give the "
              "seconds to wait", file=err)
        return 2
    command = {"source": "cli", "command": args.command}
    for key in COMMANDS[args.command]:
        command[key] = getattr(args, key)
    if getattr(args, "when_started", False):
        command["when_started"] = True
    try:
        data = SaveRoot.open(args.data, create=False)
    except OSError as failure:
        print(f"seed-server play admin: the data directory cannot be opened: {failure.strerror or failure}", file=err)
        return 2
    try:
        if args.command == "unfinished":          # (it makes nothing where there is nothing)
            try:
                if data.kind(PLAY_DIR) != "dir":
                    raise FileNotFoundError
                root = data.sub(PLAY_DIR)
            except OSError:
                print(f"seed-server play admin: <data>/{PLAY_DIR} is not there or cannot be read: this is not the data of a server that "
                      "had the play API, or not to be read by you", file=err)
                return 1
            with root:
                return _unfinished(root, args.wait, out, err)
        root = data.sub(PLAY_DIR, create=True)
        try:
            if args.command in WAITING and not args.when_started and not server_running(root):
                print(f"refused: no server is running, and nothing was left. A {args.command} cannot be undone, and one left now "
                      "would be done at the next start, whoever that player is by then: give it once the server runs, or add "
                      "--when-started to leave it all the same", file=err)
                return 1
            root.makedirs(INBOX)
            name = f"{int(time.time() * 1000):013d}-{secrets.token_hex(4)}.json"
            root.write_atomic(f"{INBOX}/{name}", encode(command))
            running = server_running(root)
            removal = args.command in WAITING and not args.when_started       # (one the next start would refuse)

            def taken_back() -> bool:
                try:
                    return take_back(root, name)
                except OSError:                     # gone: a server took it; or nobody can say
                    return False
            if removal and not running and taken_back():
                print("refused: the server stopped before it took the command: nothing was done, and nothing was left. Give it "
                      "again once the server runs", file=err)
                return 1
            if removal and running and args.wait == 0:
                print("queued: the server carries it out within a second; should it stop before that, nothing is done, and its "
                      "log says so at the next start", file=out)
                return 0
            if not removal and (args.wait == 0 or not running):
                where = "the server carries it out within a second" if running else \
                    "no server is running: it is carried out when the server starts"
                print(f"queued: {where}", file=out)
                return 0 if running or args.wait == 0 else 3
            deadline = time.monotonic() + args.wait
            while time.monotonic() < deadline:
                if root.kind(f"{DONE}/{name}") == "file":
                    raw = root.read_bytes(f"{DONE}/{name}", limit=MAX_FILE_BYTES)
                    root.remove(f"{DONE}/{name}")
                    answer = json.loads(raw.decode("utf-8"))
                    if answer.get("ok"):
                        _print_answer(answer.get("result"), out)
                        return 0
                    print(f"refused: {answer.get('error')}", file=err)
                    return 1
                time.sleep(0.1)
            if removal and taken_back():
                print("refused: the server did not take the command in that time (it may be stopping): nothing was done, and "
                      "nothing was left. Give it again", file=err)
                return 1
            if removal:
                print("the server took the command and has not answered yet: whether it was done is not known. Look at the player "
                      "before giving it again; a server that stops in the middle says so in its log at the next start", file=err)
                return 3
            print("queued, but the server has not answered yet: it is carried out when the server gets to it",
                  file=err)
            return 3
        finally:
            root.close()
    finally:
        data.close()
