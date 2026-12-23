"""The MCP stdio transport of The Seed: newline-delimited JSON-RPC 2.0 on stdin/stdout, and the process's signals.

One JSON object per line. Logs and diagnostics go to stderr only; stdout carries protocol messages and nothing else.
Supported methods: initialize, notifications/initialized, ping, tools/list, tools/call (the tools are
`theseed.mcp.tools`). Oversized lines, malformed JSON and requests that cannot be represented as UTF-8 JSON (unpaired
surrogates, NaN/Infinity, bottomless nesting) are rejected without stopping the loop.

Two things depend on the protocol version the session negotiated. Batch arrays: 2025-03-26 requires receivers to accept
them, so in such a session a non-empty array is processed member by member and answered with an array (a member that is
a notification gets nothing, a member that cannot be used gets its own error, and one bad member never discards the
answers to the others); every other session (and any session that has not negotiated yet) gets -32600. Error responses
whose id cannot be known: the 2025-11-25 schema makes the id optional but not null, so that session omits the member;
everywhere else it is `"id": null`. `params.task` on a request is ignored: no `tasks` capability is declared, and the
2025-11-25 task rules say a receiver without it processes the request normally.

SIGTERM, SIGHUP and SIGINT (Ctrl+C) end the server (exit status 143, 129 or 130), and on Windows Ctrl+Break (SIGBREAK,
exit status 149; an idle server hears of it with the next line, or ends with 0 when its input is closed), through `theseed.mcp.termination`: each waits while the scratch directory of a running call is made or
removed, and that directory is removed before the server exits; this module is the one place that names and installs
them. A server started with one of them ignored (a background job, `nohup`) keeps ignoring it.

    seed-mcp --root .                 # installed (from a checkout: its templates and specs are served)
    seed-mcp --root . --checkout ~/the-seed     # installed anywhere else: name the checkout to serve
    python scripts/seed_mcp.py --root .
"""

from __future__ import annotations

import argparse
import json
import math
import re
import signal
import sys
import traceback
from typing import Any

from theseed.core.text import json_nesting_exceeds

from . import awake, termination
from .termination import TerminationSignal
from .tools import (INSTRUCTIONS, MAX_ECHO_CHARS, MAX_RESULT_BYTES, SeedTools, StartupError, clip_chars)

SERVER_NAME = "the-seed"
SERVER_VERSION = "0.2.0"   # the packages' version
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
BATCH_PROTOCOL_VERSION = "2025-03-26"        # requires receivers to accept JSON-RPC batches
OPTIONAL_ID_PROTOCOL_VERSION = "2025-11-25"  # its error schema: id is optional, never null

MAX_REQUEST_BYTES = 1_048_576      # one JSON-RPC line, terminator not counted
MAX_BATCH_ITEMS = 16               # requests one batch gets to run (2025-03-26 sessions only); more get an error each
MAX_BATCH_MEMBERS = 1024           # members one batch may hold at all; more: one error for the whole batch, nothing run
#: The answers of one batch, encoded: its requests' results at their largest, and room for an error for every other
#: member. Counted as each answer is made; past it, one error for the whole batch.
MAX_BATCH_RESPONSE_BYTES = MAX_BATCH_ITEMS * MAX_RESULT_BYTES + 1_048_576


class RpcError(Exception):
    """A protocol-level failure, reported as a JSON-RPC error object."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def rpc_error(req_id, code: int, message: str, *, omit_null_id: bool = False) -> dict:
    """A JSON-RPC error response.

    JSON-RPC 2.0 wants `"id": null` when the id cannot be known; the 2025-11-25 MCP schema makes
    the member optional and forbids null, so a session that negotiated it passes `omit_null_id`.
    """
    error = {"code": code, "message": message}
    if req_id is None and omit_null_id:
        return {"jsonrpc": "2.0", "error": error}
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def _valid_id(value: Any) -> bool:
    """JSON-RPC ids this server accepts: a string or an integer (bool is not an integer here)."""
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


class _NonFiniteNumber(ValueError):
    """`NaN`, `Infinity` and `-Infinity` are not JSON, so json.loads has to refuse them."""


def _reject_constant(name: str):
    raise _NonFiniteNumber(f"{name} is not a JSON number")


def unwritable_reason(value: Any) -> str | None:
    """Why `value` (parsed from one request line) cannot be written back as UTF-8 JSON; None when it can.

    That is a lone surrogate escape (json.loads has already joined the escaped pairs, so one that is left
    is unpaired) in a string or a key, or a number that is not finite (`1e999`). Iterative: a deeply
    nested request must not recurse.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _SURROGATE_RE.search(item):
                return "an unpaired surrogate escape"
        elif isinstance(item, float):
            if not math.isfinite(item):
                return "a number that is not finite (NaN or Infinity)"
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return None


def encode_message(payload: dict | list, *, omit_null_id: bool = False) -> bytes:
    """One stdout line: UTF-8 JSON (an object, or an array for a batch) plus LF. Never raises."""
    for ensure_ascii in (False, True):
        try:
            text = json.dumps(payload, ensure_ascii=ensure_ascii, allow_nan=False,
                              separators=(",", ":"))
            return text.encode("utf-8") + b"\n"
        except (TypeError, ValueError, UnicodeEncodeError):
            continue
    fallback = rpc_error(None, -32603, "internal error: response is not valid JSON",
                         omit_null_id=omit_null_id)
    return json.dumps(fallback, separators=(",", ":")).encode("ascii") + b"\n"


class SeedServer(SeedTools):
    """One MCP session over one trusted pack root: the tools (`SeedTools`) behind the JSON-RPC protocol.

    `SeedServer(root, checkout)` opens its own roots (the stdio transport: one process, one session).
    `SeedServer.over(tools)` is a session over tools that are open already (a transport that serves many sessions over
    one pinned root, as the HTTP server does): it has its own protocol state and shares everything else."""

    def __init__(self, root, checkout=None):
        super().__init__(root, checkout)
        self.initialized = False
        self.protocol_version: str | None = None

    @classmethod
    def over(cls, tools: SeedTools) -> "SeedServer":
        """A new session over `tools`, opened already: the same roots, the same tools and the same answers as a session
        that opened them itself, a protocol state of its own (not initialized yet). Closing it closes nothing: the
        roots belong to `tools` and to whoever opened them."""
        session = cls.__new__(cls)
        session.__dict__.update(tools.__dict__)
        session.__dict__["_shared_tools"] = tools
        session.initialized = False
        session.protocol_version = None
        return session

    def close(self) -> None:
        """Release the roots this session opened (a session made by `over` opened none)."""
        if "_shared_tools" not in self.__dict__:
            super().close()

    # ---------------------------------------------------------------- JSON-RPC

    def error(self, req_id, code: int, message: str) -> dict:
        """An error response in the form the negotiated protocol version allows (see rpc_error)."""
        return rpc_error(req_id, code, message,
                         omit_null_id=self.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION)

    def tool_specs(self) -> list[dict]:
        return [tool.spec() for tool in self.tools.values()]

    def initialize(self, params: dict) -> dict:
        if self.initialized:
            raise RpcError(-32600, "invalid request: initialize has already been answered "
                                   "in this session")
        requested = params.get("protocolVersion")
        if not isinstance(requested, str) or not requested.strip():
            raise RpcError(-32602, "invalid params: initialize needs a protocolVersion string")
        capabilities = params.get("capabilities")
        if not isinstance(capabilities, dict):
            raise RpcError(-32602, "invalid params: initialize needs a capabilities object")
        client = params.get("clientInfo")
        if not isinstance(client, dict):
            raise RpcError(-32602, "invalid params: initialize needs a clientInfo object")
        for key in ("name", "version"):
            value = client.get(key)
            if not isinstance(value, str) or not value.strip():
                raise RpcError(-32602, f"invalid params: clientInfo.{key} must be a non-empty string")
        version = (requested if requested in SUPPORTED_PROTOCOL_VERSIONS
                   else DEFAULT_PROTOCOL_VERSION)
        self.initialized = True
        self.protocol_version = version
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    def require_initialized(self, method: str) -> None:
        if not self.initialized:
            raise RpcError(-32002, f"server is not initialized: send initialize before {method}")

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            return self.initialize(params)
        if method == "ping":                 # the liveness check is allowed before initialize
            return {}
        if method == "tools/list":
            self.require_initialized(method)
            if "cursor" in params:           # this server never issues one: whatever comes back is invalid
                if not isinstance(params["cursor"], str):
                    raise RpcError(-32602, "invalid params: cursor must be a string")
                raise RpcError(-32602, "invalid params: this server lists every tool in one page and "
                                       "never issues a cursor, so no cursor is valid")
            return {"tools": self.tool_specs()}
        if method == "tools/call":
            self.require_initialized(method)
            return self.call_tool(params)
        raise RpcError(-32601, f"method not found: {clip_chars(method, MAX_ECHO_CHARS)}")

    def call_tool(self, params: dict) -> dict:
        """A `tools/call`: the envelope is checked here (a JSON-RPC error when it is unusable), the call itself is
        `run_tool`'s."""
        # `params.task` is deliberately not looked at. This server declares no `tasks` capability, and
        # the 2025-11-25 task rules say a receiver without it processes the request normally and
        # ignores the task augmentation: the tool runs once, and the result is the ordinary one.
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(-32602, "invalid params: tools/call needs a tool name")
        if "arguments" in params:            # an explicit null is not the same as no arguments
            arguments = params["arguments"]
            if not isinstance(arguments, dict):
                raise RpcError(-32602, "invalid params: arguments must be an object")
        else:
            arguments = {}
        tool = self.tools.get(name)
        if tool is None:
            raise RpcError(-32602, f"unknown tool: {clip_chars(name, MAX_ECHO_CHARS)}")
        return self.run_tool(tool, arguments)

    def process(self, raw: bytes) -> dict | list | None:
        """One request line in; one response out: an object, an array for a batch, None for nothing."""
        message, problem = self.decode(raw)
        return problem if problem is not None else self.handle(message)

    def decode(self, raw: bytes) -> tuple[object, dict | None]:
        """(the JSON value of a request line, None), or (None, the error response) when it is not UTF-8 JSON. The one
        place a request is parsed: a transport that must look at a message first (HTTP) decodes it here, once."""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, self.error(None, -32700, "parse error: request is not valid UTF-8")
        if json_nesting_exceeds(text):
            return None, self.error(None, -32700, "parse error: request is not valid JSON")
        try:
            return json.loads(text, parse_constant=_reject_constant), None
        except _NonFiniteNumber:
            return None, self.error(None, -32700, "parse error: NaN and Infinity are not valid JSON")
        except (ValueError, RecursionError):
            return None, self.error(None, -32700, "parse error: request is not valid JSON")

    def handle(self, message) -> dict | list | None:
        """The answer to a decoded request line: an object, an array for a batch, None for nothing."""
        if isinstance(message, list):
            return self.process_batch(message)
        return self.process_message(message)

    def process_batch(self, items: list) -> dict | list | None:
        """A JSON array. Only a session that negotiated 2025-03-26 may send one: that revision
        requires receivers to accept batches, and every later revision removed them.

        The line as a whole is either an array this session may send, or it is rejected; everything
        else is judged per member (JSON-RPC 2.0 section 6). Each member is classified and answered on
        its own: a notification gets nothing, a request gets its own result or error, and a member
        that cannot be used (not an object, an unpaired surrogate, a number that is not finite) gets
        an error of its own without taking the answers to its neighbours with it. The size limit is a
        limit on the *work*: the first MAX_BATCH_ITEMS requests run, a later one is answered with an
        error and not run. Notifications and responses cost nothing and do not count.

        Two more bounds keep the answer in proportion to the work: a batch of more than MAX_BATCH_MEMBERS
        members is refused whole, before any member is looked at, and the answers are counted, encoded, as
        they are made: one that would take them past MAX_BATCH_RESPONSE_BYTES ends the batch with one
        error instead of a list that size. Either way the answer is one bounded error.
        """
        if self.protocol_version != BATCH_PROTOCOL_VERSION:
            return self.error(None, -32600, "invalid request: batch arrays are only accepted in a session "
                                            f"that negotiated protocol version {BATCH_PROTOCOL_VERSION} "
                                            "(send one object per line)")
        if not items:
            return self.error(None, -32600, "invalid request: an empty batch")
        if len(items) > MAX_BATCH_MEMBERS:
            return self.error(None, -32600, f"invalid request: a batch holds at most {MAX_BATCH_MEMBERS} members; "
                                            "this one was not run (send fewer in one line)")
        gate = _BatchGate(MAX_BATCH_ITEMS)
        omit = self.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION
        responses, size = [], 2                          # the brackets and the line end of the array
        for item in items:
            response = self.process_message(item, gate)
            if response is None:                         # notifications (and responses) get none
                continue
            size += len(encode_message(response, omit_null_id=omit))      # the answer and its separator
            if size > MAX_BATCH_RESPONSE_BYTES:
                return self.error(None, -32600, f"invalid request: the answers to this batch would pass "
                                                f"{MAX_BATCH_RESPONSE_BYTES} bytes; send fewer requests in one line")
            responses.append(response)
        return responses or None                         # never an empty array

    def unusable(self, message, problem: str) -> dict | None:
        """The answer to a message that is JSON but cannot be written back as UTF-8 JSON.

        That is an unpaired surrogate escape or a number that is not finite. What can still be told
        from the message decides: a response is ignored like every response, a notification is never
        answered (not even about this), a request is answered with its own id when that id is itself
        sound, and anything else gets one error with no id.
        """
        echo = None
        if isinstance(message, dict):
            if "method" not in message and ("result" in message or "error" in message):
                return None
            if "id" not in message and isinstance(message.get("method"), str):
                return None
            echo = message.get("id")
            if isinstance(echo, str):
                echo = None if _SURROGATE_RE.search(echo) else echo     # the id itself may be the lone surrogate
            elif not _valid_id(echo):
                echo = None
        return self.error(echo, -32700, f"parse error: request contains {problem}")

    def process_message(self, message, gate: "_BatchGate | None" = None) -> dict | None:
        """One JSON value that should be a request, notification or response object."""
        problem = unwritable_reason(message)
        if problem is not None:
            return self.unusable(message, problem)
        if not isinstance(message, dict):
            return self.error(None, -32600, "invalid request: expected a JSON-RPC object")
        # Classify responses first: this server never sends a request, so anything that carries
        # result/error and no method is a response and is ignored — whatever its id looks like.
        if "method" not in message and ("result" in message or "error" in message):
            return None
        is_request = "id" in message
        req_id = message.get("id")
        echo_id = req_id if (is_request and _valid_id(req_id)) else None
        if message.get("jsonrpc") != "2.0":
            return self.error(echo_id, -32600, 'invalid request: jsonrpc must be "2.0"')
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self.error(echo_id, -32600, "invalid request: method must be a non-empty string")
        if is_request and not _valid_id(req_id):
            return self.error(None, -32600, "invalid request: id must be a string or an integer")
        if method.startswith("notifications/"):
            if is_request:
                return self.error(req_id, -32601, f"method not found: {clip_chars(method, MAX_ECHO_CHARS)}")
            return None                  # client notifications are never answered
        if not is_request:
            return None                      # a notification never gets a response
        if "params" in message:              # an explicit null is not the same as omitted
            params = message["params"]
            if not isinstance(params, dict):
                return self.error(req_id, -32602, "invalid params: params must be an object")
        else:
            params = {}
        if gate is not None and not gate.take():
            return self.error(req_id, -32600, f"invalid request: a batch runs at most {MAX_BATCH_ITEMS} "
                                              "requests and this one was not run (send it in another line)")
        try:
            result = self.dispatch(method, params)
        except RpcError as exc:
            return self.error(req_id, exc.code, exc.message)
        except Exception as exc:             # never let one call kill the loop
            traceback.print_exc(file=sys.stderr)
            return self.error(req_id, -32603, f"internal error: {type(exc).__name__}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    # ---------------------------------------------------------------- transport

    def write(self, stdout, payload: dict | list) -> bool:
        data = encode_message(payload, omit_null_id=self.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION)
        try:
            stdout.write(data)
            stdout.flush()
        except (OSError, ValueError):        # a closed pipe, EIO, ECONNRESET, a closed file: nobody is listening
            return False
        return True

    def serve(self, stdin, stdout) -> int:
        while True:
            if termination._terminating is not None:     # a signal whose exception was lost on the way up still ends the server
                raise TerminationSignal(termination._terminating)
            try:
                line = self.read_line(stdin)
            except (OSError, ValueError):
                break
            if termination._terminating is not None:     # (whatever came with it)
                raise TerminationSignal(termination._terminating)
            if line is None:
                break
            if line is OVERSIZE:
                if not self.write(stdout, self.error(
                        None, -32600, f"request line exceeds the {MAX_REQUEST_BYTES}-byte limit")):
                    break
                continue
            if not line.strip():
                continue
            try:
                response = self.process(line)
            except Exception as exc:         # last resort: the loop keeps serving whatever happens
                traceback.print_exc(file=sys.stderr)
                response = self.error(None, -32603, f"internal error: {type(exc).__name__}")
            if response is not None and not self.write(stdout, response):
                break
        return 0

    @staticmethod
    def read_line(stream):
        """One line, at most MAX_REQUEST_BYTES of content; OVERSIZE when the limit is passed.
        The terminator (LF or CRLF) is read and does not count against the limit."""
        chunk = stream.readline(MAX_REQUEST_BYTES + 2)
        if not chunk:
            return None
        terminated = chunk.endswith(b"\n")
        content = chunk[:-1] if terminated else chunk
        if terminated and content.endswith(b"\r"):
            content = content[:-1]
        if len(content) > MAX_REQUEST_BYTES:
            if not terminated:
                while True:                   # drain the rest so the stream stays in sync
                    rest = stream.readline(MAX_REQUEST_BYTES + 2)
                    if not rest or rest.endswith(b"\n"):
                        break
            return OVERSIZE
        return chunk


class _BatchGate:
    """How many more requests of one batch may run."""

    def __init__(self, limit: int):
        self.left = limit

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


class _Oversize:
    """Sentinel: the request line was longer than MAX_REQUEST_BYTES."""


OVERSIZE = _Oversize()


# --------------------------------------------------------------------------- entry point


TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP", "SIGINT", "SIGBREAK")


def install_termination_handlers() -> None:
    """Make SIGTERM, SIGHUP and SIGINT (and Ctrl+Break on Windows) raise (see _exit_on_signal), each deferred while the
    scratch directory is made or removed: each would otherwise end the process with a scratch directory still on disk,
    or cut its creation or its removal in half (Ctrl+C as Python's KeyboardInterrupt, wherever it lands). The one place
    the server names a signal; one this platform does not have is skipped, and one the server was started with ignored (a
    background job, `nohup`, a supervisor that keeps Ctrl+C for itself) is left so. None of them is waited past
    (`theseed.mcp.awake`)."""
    installed, termination._terminating = [], None
    for name in TERMINATION_SIGNALS:
        try:
            signum = getattr(signal, name)
            if signal.getsignal(signum) is signal.SIG_IGN:
                continue
            signal.signal(signum, termination._exit_on_signal)
            installed.append(signum)
        except (AttributeError, ValueError):     # no such signal here, or not the main thread: nothing to install
            pass
    awake.listen(installed, lambda: termination._terminating is not None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="The Seed — MCP stdio server (read-only specs and templates, offline zone validation)")
    parser.add_argument("--root", default=".",
                        help="trusted pack root for zone validation (default: current directory)")
    parser.add_argument("--checkout", default=None,
                        help="the repository checkout whose templates/ and specs are served (default: the checkout "
                             "this server runs from; an installed copy outside one needs this)")
    args = parser.parse_args(argv)
    install_termination_handlers()
    out = sys.stdout.buffer
    sys.stdout = sys.stderr               # anything that is not a protocol message goes to stderr
    try:
        server = SeedServer(args.root, args.checkout)
        try:
            return server.serve(sys.stdin.buffer, out)
        finally:
            server.close()
    except StartupError as exc:           # unsupported platform, unusable --root or checkout
        print(f"seed_mcp: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except TerminationSignal as exc:      # raised by the signal handler
        return exc.code
    finally:
        awake.stop()
        termination._terminating = None      # (it was this server that was asked)
