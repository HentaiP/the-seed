"""Players see each other walk in a 3D scene (`play.presence`, off by default).

Where somebody stands is a picture and nothing else. It comes from their browser, so it may be a lie; it is told to the
browsers of whoever stands near, and to nobody besides: no engine, no model, no record, no log. Nothing here writes to the
play service; `PlayService.presence_of`, which only reads, is all it asks. A turn is the same whoever walks around it. What is
kept is whom somebody does not want to see, and that alone (`play_store.Blocks`).

One active presence (RFC 6455, `GET /play/v1/presence`) per player. A second connection may overlap during reconnect. The request is judged as every other one of /play is
(`play_http`: the session cookie, the membership), and has to name an allowed Origin; the first message then brings the
session's CSRF token and view, which a page of another site does not have. All the sockets belong to one thread (`Hub`):
its state has no lock, and a client that reads slowly holds up nobody.

Client → server, text, each at most MAX_MESSAGE bytes:
  {"scene": code, "csrf": token, "view": view, "name": bool}    first, once; name: whoever stands beside me may read my name
  [x, y, z, turn, act]     where I am: whole centimetres of the scene, 1/256 of a full turn, what I do (0…ACTS-1). WAVES is taken
                           for so long, and again only so much later: until then they are told to stand. SITS is theirs to say, as walking is
  0                        I am nowhere others can be (a cut scene, a page of the scene's own): gone at once
  1                        the page is not looked at: I stand for AWAY_SECONDS more, then I am gone. Nothing is sent to me,
                           and after AWAY_KEPT seconds the connection ends (AWAY): it holds one of the places
  {"block": code}          this one, whom I am shown or was a moment ago, and I see each other no more. It is kept
                           (the answer: {"block": code, "ok": 1}; 0: it did not come to be)
  {"unblock": true}        … nor anybody I ever said this of
Server → client:
  {"tick": ms}             hello: how often it speaks at most; "blocked": 1 when there is anybody I said that of
  {"t": n, "all": 1, "p": [[code, x, y, z, turn, act, age, look], …], "g": [code, …], "n": {code: name}}
      t: the tick; all: whoever is not in p is gone; p: who moved (look, 0…LOOKS-1, only the first time; age: how many ms
      before this tick they said so); g: who is gone; n: the name of one who stands beside and lets it be read. What there is nothing of is left out.
  … "h": {code: what}        with `play.loop`: what somebody holds, as the world calls it ("" for nothing), when they are first told of and when it is another

A code stands for one stay of one player in one scene: random, another one the next time. Never a player id, never an
account. Who is not seen sees nobody: `name` and the page's own switch are the player's, and there is no way to watch
without being watched, but for the `shown_max` nearest that each is shown.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import hashlib
import hmac
import json
import math
import re
import secrets
import selectors
import socket
import threading
import time

from .play_store import Window

TICK = 0.2                              # seconds between two pictures
MAX_MESSAGE = 512                       # bytes of one message of a client; a longer one ends the connection
READ = 4096
HELLO_SECONDS = 5.0                     # for the first message
QUIET_SECONDS, LOST_SECONDS = 15.0, 40.0        # nothing heard: asked (a ping), then taken for lost
LINGER_SECONDS = 5.0                    # a connection that broke: they stand still for so long, and may come back
AWAY_SECONDS = 10.0
AWAY_KEPT = 60.0                        # so long a page nobody looks at keeps its connection
CLOSE_SECONDS = 1.0                     # for the other side to hear why
STOP_SECONDS = 5.0
STUCK_SECONDS = 10.0                    # a client that takes nothing for so long is let go
LOOK_EVERY = 5                          # ticks between two choices of whom somebody is shown
CHECK_SECONDS = 1.0                     # how often the sessions and the zones are looked at
MESSAGES_A_SECOND, BURST = 12.0, 24.0   # more are not looked at
FLOOD = 300                             # … and so many not looked at end the connection
SHUT_SECONDS = 60.0                     # after which its player may come again
COMES_A_MINUTE = 20                     # connections of one player
SPEED, SLACK = 14.0, 3.0                # metres a second somebody may go, and what a late message may add
JUMP_SECONDS = 3.0                      # between two jumps (a gate, a way back): in between nobody flickers across the place
BESIDE = 4.0                            # metres within which a name may be read
HIGH = 100_000                          # centimetres up or down at most
STAY_SECONDS = 3.0                      # between the beginnings of two stays of one player: nobody blinks, or jumps by going and coming
ACTS, LOOKS = 8, 8
STAND, WAVES, SITS = 0, 5, 6
WAVE_SECONDS, WAVE_EVERY = 2.5, 4.0     # how long one wave is shown at most, and from the beginning of one to that of the next
LEFT_KEPT = 50                          # who was shown last and is not any more, for one connection: they can be blocked still
OLD_MS = 5000                           # the most that is said of how long ago somebody said where they are: they stand
SEND_BUFFER = 32 * 1024                 # what a slow client may be behind: the next picture has everything it needs
CODE = re.compile(r"[A-Za-z0-9_-]{1,32}")
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PROTOCOL = "seed.presence.1"

NORMAL, STOPPING, BROKEN, NOT_TEXT, TOO_BIG = 1000, 1001, 1002, 1003, 1009
BAD, ELSEWHERE, AWAY, NOT_IN, FLOODED, VIEW_CHANGED = 4000, 4001, 4002, 4003, 4008, 4009


class Refused(Exception):
    """What a client sent ends its connection, with this code."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


def accept_of(key: str) -> str | None:
    """`Sec-WebSocket-Accept` for a `Sec-WebSocket-Key`; None for one that is not 16 bytes in base64."""
    try:
        if len(base64.b64decode(key.encode("ascii"), validate=True)) != 16:
            return None
    except ValueError:
        return None
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + GUID).digest()).decode("ascii")


def frame(opcode: int, payload: bytes) -> bytes:
    size = len(payload)
    head = bytes((0x80 | opcode, size)) if size < 126 else bytes((0x80 | opcode, 126)) + size.to_bytes(2, "big") \
        if size < 65536 else bytes((0x80 | opcode, 127)) + size.to_bytes(8, "big")
    return head + payload


def take_frame(buffer: bytearray) -> tuple[int, bytes] | None:
    """The first whole frame of `buffer`, taken out of it, or None when more has to come. Refused for all this protocol
    has no use for: an unmasked frame, an extension's bits, a message in parts, one that is too long (by its head alone)."""
    if len(buffer) < 2:
        return None
    first, second = buffer[0], buffer[1]
    opcode, size, at = first & 15, second & 127, 2
    if first & 0x70 or not second & 0x80 or opcode not in (1, 2, 8, 9, 10):
        raise Refused(BROKEN)
    if opcode >= 8 and size > 125:
        raise Refused(BROKEN)
    if not first & 0x80 or size == 127:
        raise Refused(TOO_BIG if first & 0x80 else BROKEN)
    if size == 126:
        if len(buffer) < 4:
            return None
        size, at = int.from_bytes(buffer[2:4], "big"), 4
    if size > MAX_MESSAGE:
        raise Refused(TOO_BIG)
    if len(buffer) < at + 4 + size:
        return None
    mask, data = bytes(buffer[at:at + 4]), bytes(buffer[at + 4:at + 4 + size])
    del buffer[:at + 4 + size]
    whole = (mask * (size // 4 + 1))[:size]
    return opcode, (int.from_bytes(data, "big") ^ int.from_bytes(whole, "big")).to_bytes(size, "big")


def _no_number(_text):
    raise ValueError("not a whole number")


def read_message(data: bytes):
    """What a client said, or Refused. A place is a tuple of five whole numbers (their range is judged against the scene)."""
    try:
        value = json.loads(data.decode("utf-8"), parse_float=_no_number, parse_constant=_no_number)
    except (ValueError, RecursionError):
        raise Refused(BAD) from None
    if isinstance(value, list):
        if len(value) == 5 and all(type(v) is int for v in value):
            return tuple(value)
    elif isinstance(value, dict) or type(value) is int and value in (0, 1):
        return value
    raise Refused(BAD)


class _Person:
    """One stay of one player in one scene, as others see it. Their connection may be gone for a moment (`line` None)."""

    __slots__ = ("pid", "scene", "zone", "view", "code", "look", "name", "hand", "place", "at", "rev", "jumped", "wanted", "until", "line", "said", "said_at")

    def __init__(self, pid: str, scene: str, zone: str, look: int):
        self.view = None
        self.pid, self.scene, self.zone, self.look = pid, scene, zone, look
        self.code = secrets.token_urlsafe(6)
        self.name = None                        # only when they let it be read
        self.hand = None                        # what they hold (None: it is not told)
        self.place = None
        self.at = 0.0
        self.rev = 0
        self.jumped = -math.inf
        self.wanted = None                      # where they said they jumped to, too soon after the last jump
        self.until = None                       # when they are gone, unless they come back before
        self.line = None
        self.said, self.said_at = "", -1        # their entry of one tick


class _Line:
    """One connection."""

    __slots__ = ("sock", "pid", "key", "inbox", "outbox", "began", "heard", "asked", "person", "view", "scene", "zone", "place", "left", "name", "names_ok", "hand", "hands",
                 "budget", "budget_at", "extra", "known", "named", "shown", "turn", "stuck", "closing", "clean", "done", "away", "away_at", "fresh", "wants_write")

    def __init__(self, sock, pid: str, key: str, inbox: bytes, now: float, turn: int):
        self.sock, self.pid, self.key = sock, pid, key
        self.inbox, self.outbox = bytearray(inbox), bytearray()
        self.began = self.heard = self.budget_at = now
        self.asked = None
        self.person = None
        self.scene = None                       # said in the first message, and one of the settings'
        self.zone = None                        # where their player is, when that is one of its zones
        self.place = None                       # where they last said they are, as long as they are to be seen there
        self.left: dict[str, str] = {}          # code → player, of those they were shown last
        self.view = None
        self.name, self.names_ok = "", False
        self.hand = None
        self.hands: dict[str, str] = {}         # code → what they were told that one holds
        self.budget, self.extra = BURST, 0
        self.known: dict[str, tuple[_Person, int]] = {}
        self.named: set[str] = set()
        self.shown: list[_Person] = []
        self.turn = turn
        self.stuck = None
        self.closing = None
        self.clean = False
        self.away, self.away_at = False, 0.0
        self.fresh = True                       # they are told everybody anew
        self.wants_write = False
        self.done = threading.Event()


class Hub:
    """The one thread every presence connection belongs to. `ask` is `PlayService.presence_of`, `csrf_for` the service's, `key`
    its key (for the look of a character). `begin` and `hold` are the request handlers' (any thread); everything else is this
    thread's alone."""

    def __init__(self, cfg, *, connection_limit: int, ask, csrf_for, key: bytes, blocks, log=lambda line: None, now=time.monotonic):
        self.cfg, self.ask, self.csrf_for, self.key, self.blocks, self.log, self.now = cfg, ask, csrf_for, key, blocks, log, now
        self.connection_limit = connection_limit
        self.scenes = dict(cfg.scenes)
        self.radius = cfg.radius_m * 100
        self.lock = threading.Lock()                    # of the three below, and a leaf: nothing is taken while holding it
        self.held: collections.Counter = collections.Counter()      # player → connections let in
        self.shut: dict[str, float] = {}                # player → until when none is
        self.comes = Window(COMES_A_MINUTE, 60)
        self.new: collections.deque = collections.deque()
        self.lines: set[_Line] = set()
        self.people: dict[str, dict[str, _Person]] = {code: {} for code in self.scenes}         # scene → player → their stay
        self.stays: dict[str, float] = {}               # player → when their last stay began, for STAY_SECONDS
        self.waves: dict[str, float] = {}               # player → when they last began to wave, for WAVE_EVERY
        self.unkept = False                             # it was said that the blocks could not be written
        self.count = self.turns = 0
        self.stopping = False
        with contextlib.ExitStack() as opening:
            self.selector = selectors.DefaultSelector()
            opening.callback(self.selector.close)
            self.wake_in, self.wake_out = socket.socketpair()
            for sock in (self.wake_in, self.wake_out):
                opening.callback(sock.close)
            for sock in (self.wake_in, self.wake_out):
                sock.setblocking(False)
            self.selector.register(self.wake_in, selectors.EVENT_READ, None)
            self.thread = threading.Thread(target=self._loop, name="seed-presence", daemon=True)
            self.thread.start()
            opening.pop_all()  # the loop closes them now

    # ------------------------------------------------------------------ the request handlers' side

    def begin(self, pid: str) -> tuple[int, int | None]:
        """(Reservation order, retry delay). On success call hold or drop, even if writing 101 fails."""
        now = self.now()
        with self.lock:
            until = self.shut.get(pid, 0.0)
            if now < until:
                return 0, math.ceil(until - now)
            self.shut.pop(pid, None)
            self.comes.prune(now)
            wait = self.comes.retry_after(pid, now)
            if wait is not None:
                return 0, wait
            # One overlap on reconnect. Count reservations too, from before 101 until drop.
            if self.held[pid] >= 2 or sum(self.held.values()) >= self.connection_limit:
                return 0, 1
            if self.stopping or pid not in self.held and len(self.held) >= self.cfg.max_people:
                return 0, 30
            self.comes.take(pid, now)
            self.held[pid] += 1
            self.count += 1
            return self.count, None

    def drop(self, pid: str) -> None:
        with self.lock:
            self.held[pid] -= 1
            if self.held[pid] <= 0:
                del self.held[pid]

    def hold(self, sock, pid: str, key: str, inbox: bytes = b"", *, order: int) -> None:
        """Give the hub a connection that was answered 101, and wait until it is over; closing the socket is the caller's."""
        try:
            line = _Line(sock, pid, key, inbox, self.now(), order)
            with self.lock:
                if self.stopping:
                    return
                self.new.append(line)
            self._wake()
            while not line.done.wait(5):
                if not self.thread.is_alive():
                    break
        finally:
            self.drop(pid)

    def close(self) -> None:
        with self.lock:
            self.stopping = True
        self._wake()
        self.thread.join(STOP_SECONDS)          # (what it has not written then, the service's stop does: `Blocks.settle`)

    def _wake(self) -> None:
        try:
            self.wake_out.send(b"x")
        except OSError:                                 # it is being woken already, or is gone
            pass

    # ------------------------------------------------------------------ the thread

    def _loop(self) -> None:
        tick = check = self.now()
        try:
            while True:
                for key, events in self.selector.select(max(0.0, min(tick, check) - self.now())):
                    line = key.data
                    if line is None:
                        try:
                            while self.wake_in.recv(1024):
                                pass
                        except OSError:
                            pass
                        continue
                    if events & selectors.EVENT_WRITE:
                        self._flush(line)
                    if events & selectors.EVENT_READ and line in self.lines:
                        self._read(line)
                while self.new:
                    self._take(self.new.popleft())
                if self.stopping:
                    return
                now = self.now()
                if now >= check:
                    check = now + CHECK_SECONDS
                    self._check(now)
                if now >= tick:
                    tick = max(tick + TICK, now)
                    self._tick(now)
        except Exception as failure:            # noqa: BLE001 - its type alone; the players play on without seeing each other
            self.log(f"presence stopped: {type(failure).__name__}")
        finally:
            with self.lock:
                self.stopping = True
            self._end_lines()
            self._keep_blocks()
            self.selector.close()
            self.wake_in.close()
            self.wake_out.close()

    def _end_lines(self) -> None:
        # Only registered sockets are non-blocking. Never append a close
        # frame in the middle of a partially written data frame.
        try:
            for line in self.lines:
                if line.closing is None and not line.outbox:
                    try:
                        line.sock.send(frame(8, STOPPING.to_bytes(2, "big")))
                    except OSError:
                        pass
        finally:
            for line in self.lines:
                line.done.set()
            while self.new:
                self.new.popleft().done.set()

    def _take(self, line: _Line) -> None:
        self.lines.add(line)
        try:
            line.sock.setblocking(False)
            line.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
            line.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.selector.register(line.sock, selectors.EVENT_READ, line)
        except (OSError, ValueError):
            self._over(line)
            return
        if line.inbox:
            self._hear(line)

    def _read(self, line: _Line) -> None:
        try:
            data = line.sock.recv(READ)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            self._over(line)
            return
        if line.closing is not None:                    # it was told why; whatever else it says is not read
            return
        line.heard, line.asked = self.now(), None
        line.inbox += data
        self._hear(line)

    def _hear(self, line: _Line) -> None:
        try:
            while line in self.lines and line.closing is None and (found := take_frame(line.inbox)) is not None:
                opcode, payload = found
                if opcode == 8:
                    line.clean = True
                    self._close(line, NORMAL)
                    return
                if not self._may(line):
                    continue
                if opcode == 9:
                    self._send(line, frame(10, payload))
                elif opcode == 2:
                    raise Refused(NOT_TEXT)
                elif opcode == 1:
                    self._said(line, read_message(payload))
        except Refused as refused:
            self._close(line, refused.code)

    def _may(self, line: _Line) -> bool:
        """Whether one more message is looked at: so many a second, a few more at once, and a flood ends it."""
        now = self.now()
        line.budget = min(BURST, line.budget + (now - line.budget_at) * MESSAGES_A_SECOND)
        line.budget_at = now
        if line.budget >= 1:
            line.budget -= 1
            return True
        line.extra += 1
        if line.extra > FLOOD:
            with self.lock:
                self.shut[line.pid] = now + SHUT_SECONDS
            raise Refused(FLOODED)
        return False

    # ------------------------------------------------------------------ what is said

    def _said(self, line: _Line, value) -> None:
        if line.scene is None:
            self._hello(line, value)
        elif isinstance(value, tuple):
            self._place(line, value)
        elif value == 0 and not isinstance(value, dict):
            line.place = None
            self._gone(line.person)
            self._forget(line)
        elif value == 1 and not isinstance(value, dict):
            if not line.away:
                line.away_at = self.now()
            line.away, line.place = True, None
            self._stands(line.person, AWAY_SECONDS)
        elif set(value) == {"block"}:
            self._block(line, value["block"])
        elif value == {"unblock": True}:
            self.blocks.clear(line.pid)
        else:
            raise Refused(BAD)

    def _hello(self, line: _Line, value) -> None:
        if not isinstance(value, dict) or set(value) != {"scene", "csrf", "view", "name"} or not isinstance(value["name"], bool) \
                or not all(isinstance(value[k], str) for k in ("scene", "csrf", "view")) or value["scene"] not in self.scenes:
            raise Refused(BAD)
        same = lambda a, b: hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("ascii"))      # noqa: E731
        found = self.ask([(line.pid, line.key)]).get(line.key)
        if not same(value["csrf"], self.csrf_for(line.key)) or found is None:
            raise Refused(NOT_IN)
        if not same(value["view"], found[2]):
            raise Refused(VIEW_CHANGED)
        for other in [x for x in self.lines if x is not line and x.pid == line.pid and x.closing is None]:
            # Request threads can hand off their sockets out of order after 101.
            if other.turn > line.turn:
                if other.scene is not None:
                    raise Refused(ELSEWHERE)
                continue                         # let a newer page finish signing in
            if other.scene is not None and other.key == line.key and other.view != found[2]:
                self._close(other, VIEW_CHANGED)
                continue
            other.clean = other.scene != value["scene"]           # (their stay goes on with this one, in the same scene)
            self._close(other, ELSEWHERE)
        line.view = found[2]
        line.scene, line.names_ok = value["scene"], value["name"]
        line.zone, line.name, line.hand = found[0] if found[0] in self.scenes[line.scene].zones else None, found[1], self._hand(found)
        previous = self.people[line.scene].get(line.pid)
        if previous is not None and previous.view != line.view:
            self._gone(previous)
            previous = None
        if previous is not None and previous.name is not None and (not line.names_ok or previous.name != line.name):
            previous.name = None
            previous.code = secrets.token_urlsafe(6)           # observers forget the old code and its name together
        self._send(line, frame(1, b'{"tick":%d%s}' % (round(TICK * 1000), b',"blocked":1' if self.blocks.of(line.pid) else b"")))

    def _place(self, line: _Line, value: tuple) -> None:
        x, y, z, turn, act = value
        low_x, low_z, high_x, high_z = self.scenes[line.scene].bounds
        if not 0 <= turn < 256 or not 0 <= act < ACTS:
            raise Refused(BAD)
        if line.away:
            line.away = False
            self._forget(line)
        line.place = value
        if line.zone is None or not (low_x * 100 <= x <= high_x * 100 and low_z * 100 <= z <= high_z * 100 and abs(y) <= HIGH):
            self._gone(line.person)             # (not where players of this scene are: nobody sees them, nor they anybody)
            return
        now, here = self.now(), self.people[line.scene]
        person = here.get(line.pid)
        if person is not None and person.zone != line.zone:           # they came back from a line that broke, and went on meanwhile
            self._gone(person)
            person = None
        if person is None:
            if now < self.stays.get(line.pid, -math.inf) + STAY_SECONDS:
                return                          # (`_check` takes it when it may be)
            self.stays[line.pid] = now
            digest = hmac.new(self.key, f"look:{line.pid}:{line.name}".encode("utf-8"), hashlib.sha256).digest()
            person = here[line.pid] = _Person(line.pid, line.scene, line.zone, digest[0] % LOOKS)
            person.view = line.view
            self._forget(line)
        if person.line is not line:
            person.line = line
            self._forget(line)
        line.person, person.until = person, None
        person.name, person.hand = line.name if self.cfg.names and line.names_ok else None, line.hand
        if act == WAVES and not self._may_wave(line.pid, now):
            value = (x, y, z, turn, STAND)
        if person.place is not None:
            far = math.dist(person.place[:3], (x, y, z)) / 100
            if far > SPEED * (now - person.at) + SLACK:
                if now < person.jumped + JUMP_SECONDS:
                    person.wanted = value       # they stay where they were seen last until then (`_tick`): who stands says it once
                    return
                person.jumped = now
        person.wanted = None
        person.at = now
        if person.place != value:
            person.place = value
            person.rev += 1

    @staticmethod
    def _hand(found: tuple) -> str | None:
        return found[3] if len(found) > 3 else None

    def _may_wave(self, pid: str, now: float) -> bool:
        """Whether they are seen to wave now: a wave has an end, and the next one is not at once, whoever comes and goes meanwhile."""
        began = self.waves.get(pid, -math.inf)
        if now >= began + WAVE_EVERY:
            self.waves[pid] = now
            return True
        return now < began + WAVE_SECONDS

    def _block(self, line: _Line, code) -> None:
        """Only somebody they are shown, or were just now, can be meant. They are told whether it holds now, and of a code that is
        none of those only that it does not. (Written by `_check`, within a second.)"""
        if not isinstance(code, str) or not CODE.fullmatch(code):
            raise Refused(BAD)
        found = line.known.get(code)
        pid = found[0].pid if found is not None else line.left.get(code)
        holds = pid is not None and self.blocks.add(line.pid, pid)
        if holds:
            for x in self.lines:                # both choose anew now
                if x.pid in (line.pid, pid):
                    x.shown = [p for p in x.shown if self._sees(x.pid, p)]
        self._send(line, frame(1, b'{"block":"%s","ok":%d}' % (code.encode("ascii"), holds)))

    def _sees(self, pid: str, person: _Person) -> bool:
        return person.pid != pid and person.pid not in self.blocks.of(pid) and pid not in self.blocks.of(person.pid)

    def _keep_blocks(self) -> None:
        try:
            self.blocks.save()
            self.unkept = False
        except Exception as failure:            # noqa: BLE001 - they hold in memory; tried again
            if not self.unkept:
                self.log(f"whom players blocked could not be written: {type(failure).__name__}")
            self.unkept = True

    # ------------------------------------------------------------------ coming and going

    def _stands(self, person: _Person | None, seconds: float) -> None:
        """They stand still where they are, or sit on if they sat, and are gone after so long."""
        if person is None:
            return
        person.until, person.wanted = self.now() + seconds, None
        if person.place[4] not in (STAND, SITS):
            person.place = (*person.place[:4], STAND)
            person.rev += 1

    def _gone(self, person: _Person | None) -> None:
        if person is None:
            return
        if self.people[person.scene].get(person.pid) is person:
            del self.people[person.scene][person.pid]
        person.until = 0.0                      # (whoever knows them is told at the next tick)
        if person.line is not None:
            person.line.person = person.line = None

    @staticmethod
    def _forget(line: _Line) -> None:
        for code, (person, _) in line.known.items():
            Hub._was_shown(line, code, person)
        line.known, line.named, line.hands, line.shown, line.fresh = {}, set(), {}, [], True

    @staticmethod
    def _was_shown(line: _Line, code: str, person: _Person) -> None:
        line.left[code] = person.pid
        if len(line.left) > LEFT_KEPT:
            del line.left[next(iter(line.left))]

    def _close(self, line: _Line, code: int) -> None:
        if line.closing is not None:
            return
        self._leave(line, code)
        line.closing = self.now()
        line.inbox.clear()
        self._send(line, frame(8, code.to_bytes(2, "big")))

    def _leave(self, line: _Line, code: int | None) -> None:
        """Who left themselves, or may not be here, is gone at once. One whose connection broke, or who has another one now, stands a while."""
        person, line.person = line.person, None
        if person is None:
            return
        person.line = None
        if code is None or code == ELSEWHERE and not line.clean:
            self._stands(person, LINGER_SECONDS)
        else:
            self._gone(person)

    def _over(self, line: _Line) -> None:
        if line not in self.lines:
            return
        self.lines.discard(line)
        line.inbox.clear()
        if line.closing is None:
            self._leave(line, None)
        try:
            self.selector.unregister(line.sock)
        except (KeyError, ValueError, OSError):
            pass
        line.done.set()

    def _send(self, line: _Line, data: bytes) -> None:
        if line not in self.lines:
            return
        line.outbox += data
        self._flush(line)

    def _flush(self, line: _Line) -> None:
        if line.outbox:
            try:
                sent = line.sock.send(line.outbox)
                del line.outbox[:sent]
            except (BlockingIOError, InterruptedError):
                pass
            except OSError:
                self._over(line)
                return
        if line.closing is not None and not line.outbox:
            self._over(line)
            return
        line.stuck = None if not line.outbox else line.stuck or self.now()
        if bool(line.outbox) != line.wants_write and line in self.lines:
            line.wants_write = bool(line.outbox)
            try:
                self.selector.modify(line.sock, selectors.EVENT_READ | (selectors.EVENT_WRITE if line.wants_write else 0), line)
            except (KeyError, ValueError, OSError):
                self._over(line)

    # ------------------------------------------------------------------ now and then

    def _check(self, now: float) -> None:
        """Once a second: who may still be here, and in which zone; what has lasted too long."""
        self._keep_blocks()
        self.stays = {pid: at for pid, at in self.stays.items() if now < at + STAY_SECONDS}
        self.waves = {pid: at for pid, at in self.waves.items() if now < at + WAVE_EVERY}
        found = self.ask([(x.pid, x.key) for x in self.lines if x.closing is None])
        for line in list(self.lines):
            if line.closing is not None:
                if now >= line.closing + CLOSE_SECONDS:
                    self._over(line)
                continue
            who = found.get(line.key)
            if who is None:
                self._close(line, NOT_IN)
            elif line.scene is None:
                if now >= line.began + HELLO_SECONDS:
                    self._close(line, BAD)
            elif who[2] != line.view or who[1] != line.name:
                self._close(line, VIEW_CHANGED)
            else:
                zone, line.hand = who[0] if who[0] in self.scenes[line.scene].zones else None, self._hand(who)
                if line.person is not None:
                    line.person.hand = line.hand
                if zone != line.zone:
                    line.zone = zone
                    self._gone(line.person)
                    self._forget(line)
                if line.person is None and line.place is not None and not line.away:
                    self._place(line, line.place)           # who stands says it only once: they are there now, or may be now
                if now >= line.heard + LOST_SECONDS or line.stuck is not None and now >= line.stuck + STUCK_SECONDS:
                    self._over(line)
                elif line.away and now >= line.away_at + AWAY_KEPT:
                    self._close(line, AWAY)
                elif now >= line.heard + QUIET_SECONDS and line.asked is None and not line.outbox:
                    line.asked = now
                    self._send(line, frame(9, b""))

    def _tick(self, now: float) -> None:
        self.turns += 1
        for here in self.people.values():
            for person in [p for p in here.values() if p.until is not None and now >= p.until]:
                self._gone(person)
            for person in here.values():
                if person.wanted is not None and now >= person.jumped + JUMP_SECONDS:
                    person.place, person.wanted, person.jumped, person.at = person.wanted, None, now, now
                    person.rev += 1
                if person.place[4] == WAVES and now >= self.waves.get(person.pid, -math.inf) + WAVE_SECONDS:
                    person.place, person.at = (*person.place[:4], STAND), now
                    person.rev += 1
        for line in list(self.lines):
            if line.closing is None and line.scene is not None and not line.away and not line.outbox:
                self._picture(line, now)

    def _picture(self, line: _Line, now: float) -> None:
        """Tell one player whom they see. What they were not told, because they read slowly, is in the next one."""
        me = line.person
        if me is None and not line.known:
            return
        if me is None:
            line.shown = []
        elif line.fresh or (self.turns + line.turn) % LOOK_EVERY == 0:
            line.shown = self._choose(line, me)
        shown = {p.code: p for p in line.shown if p.until != 0.0}
        gone = [code for code in line.known if code not in shown]
        for code in gone:
            self._was_shown(line, code, line.known.pop(code)[0])
            line.named.discard(code)
            line.hands.pop(code, None)
        said, names, hands = [], {}, {}
        for code, person in shown.items():
            before = line.known.get(code)
            if before is None or before[1] != person.rev:
                if person.said_at != self.turns:
                    x, y, z, turn, act = person.place
                    person.said, person.said_at = f'["{code}",{x},{y},{z},{turn},{act},{min(OLD_MS, max(0, round((now - person.at) * 1000)))}', self.turns
                said.append(person.said + (f",{person.look}]" if before is None else "]"))
                line.known[code] = person, person.rev
            if person.name is not None and code not in line.named and math.dist(person.place[:3], me.place[:3]) <= BESIDE * 100:
                line.named.add(code)
                names[code] = person.name
            if person.hand is not None and line.hands.get(code) != person.hand:
                line.hands[code] = hands[code] = person.hand
        if not (said or gone or names or hands or line.fresh):
            return
        out = f'{{"t":{self.turns}' + (',"all":1' if line.fresh else "") + (f',"p":[{",".join(said)}]' if said else "") \
            + (f',"g":{json.dumps(gone)}' if gone and not line.fresh else "") + (f',"n":{json.dumps(names, ensure_ascii=False)}' if names else "") \
            + (f',"h":{json.dumps(hands, ensure_ascii=False)}' if hands else "") + "}"
        line.fresh = False
        self._send(line, frame(1, out.encode("utf-8")))

    def _choose(self, line: _Line, me: _Person) -> list[_Person]:
        """The nearest that may be seen. Who is seen already is let go a little later than who is not is taken."""
        x, _, z = me.place[:3]
        known, limit, out = line.known, self.radius, []
        for person in self.people[line.scene].values():
            px, _, pz = person.place[:3]
            far = math.hypot(px - x, pz - z) * (0.85 if person.code in known else 1.0)
            if far <= limit and person.zone == me.zone and self._sees(line.pid, person):
                out.append((far, person.code, person))
        out.sort()
        return [person for _, _, person in out[:self.cfg.shown_max]]
