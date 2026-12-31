#!/usr/bin/env python3
"""Check a running seed-server from the host: /health, then one MCP session over HTTP with the token.

    python server/check_server.py --token-file DATA/secrets/token [--port 8765] [--host 127.0.0.1 [--allow-remote]]

The token goes over plain HTTP, readable on its way, so it is sent to a loopback address alone: a --host that is not one
as written (127.0.0.0/8 or ::1, an IPv4-mapped 127.x.y.z too; judged by the text alone, so a name, localhost included,
is never looked up) is refused before anything is read or sent, unless --allow-remote is given. The token file is read
once, from the file itself: it and the directory it is in are taken as themselves (the container writes below the data
directory and may put anything there), so a token that is a link, a FIFO or a directory, or one in a directory that is
a link or a junction, is refused, and nothing of what it leads to is read. What it holds is judged as the server reads
it, the token alone (32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it, not even a line end): anything else is
refused before any request is made. It asks /health (no token) and sends one request without the
token; unless /health answered `200 ok` and that request was refused (401), it stops there, so the token is never sent
to something that is not the server (another service on the port). Then it opens a session (initialize,
notifications/initialized), lists the tools and validates the first zone it is told about (--zone, default
zones/zone-001). Every step is printed; the exit status is 0 only when all of them answered as they should. Standard
library only, so it runs wherever Python 3.11+ does.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import ipaddress
import json
import os
import re
import stat
import sys

PROTOCOL = "2025-11-25"
TOKEN_RE = re.compile(rb"\A[A-Za-z0-9_-]{32,256}\Z")     # the whole file, as the server takes it: nothing around it
READ = 257                                              # one byte more than a token may hold: enough to judge the file


class NotItself(Exception):
    """The token file, or the directory it is in, is not what it says: a link, a junction or another reparse point, or
    no regular file (a FIFO, a device, a directory)."""


def read_upto(fd: int, size: int) -> bytes:
    chunks, left = [], size
    while left:
        chunk = os.read(fd, left)
        if not chunk:
            break
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def read_token(path: str, *, expected: str | None = None) -> bytes:
    """At most READ bytes of the token file, read once, from the file itself.

    The token file and the directory it is in are taken as themselves; what is above that directory is the host's and
    is followed as it resolves. On POSIX the directory is opened without following a link at it, and the token below it
    the same way and without blocking (a FIFO is never waited on); it must be a regular file. On Windows the token is
    opened as itself (FILE_FLAG_OPEN_REPARSE_POINT), must be a file that is no reparse point, and its final path must be
    that of the directory above its own, as it resolves, with the two names given: one reached through a junction or
    a link at its directory is not. NotItself when it is not; OSError when it cannot be opened or read."""
    folder, name = os.path.split(path)
    folder = folder or os.curdir
    if os.name == "nt":
        return read_token_windows(folder, name)
    itself = {errno.ELOOP, errno.EMLINK, errno.ENOTDIR, errno.ENXIO}     # a link, no directory, a socket
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as failure:
        if failure.errno in itself:
            raise NotItself from None
        raise
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC, dir_fd=directory)
    except OSError as failure:
        if failure.errno in itself:
            raise NotItself from None
        raise
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (expected is not None and expected != f"{info.st_dev}:{info.st_ino}"):
            raise NotItself
        return read_upto(fd, READ)
    finally:
        os.close(fd)


def read_token_windows(folder: str, name: str) -> bytes:
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                       wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    final = kernel32.GetFinalPathNameByHandleW
    final.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    final.restype = wintypes.DWORD
    # FILE_GENERIC_READ; every sharing mode; OPEN_EXISTING; FILE_FLAG_OPEN_REPARSE_POINT and FILE_FLAG_BACKUP_SEMANTICS,
    # so that a link or a junction at the token opens as itself, and a directory as what it is
    handle = create(os.path.join(folder, name), 0x120089, 7, None, 3, 0x00200000 | 0x02000000, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)                  # the descriptor owns the handle from here
    try:
        if os.fstat(fd).st_file_attributes & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise NotItself
        buffer = ctypes.create_unicode_buffer(32768)
        length = final(handle, buffer, 32768, 0)
        if not length or length >= 32768:
            raise ctypes.WinError(ctypes.get_last_error())
        found = buffer.value
        found = "\\\\" + found[8:] if found.startswith("\\\\?\\UNC\\") else found.removeprefix("\\\\?\\")
        above, own = os.path.split(os.path.abspath(folder))
        if os.path.normcase(found) != os.path.normcase(os.path.join(os.path.realpath(above), own, name)):
            raise NotItself
        return read_upto(fd, READ)
    finally:
        os.close(fd)


def loopback(host: str) -> bool:
    """Whether `host` is a loopback address as written: 127.0.0.0/8, ::1, or an IPv4-mapped 127.x.y.z, in the spellings
    `ipaddress` takes (one pair of brackets around it allowed, as http.client takes them). Judged by the text alone: a
    name, localhost included, is never looked up, so it is never one."""
    text = host[1:-1] if host[:1] == "[" and host[-1:] == "]" else host
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1",
                    help="a loopback address (127.0.0.0/8 or ::1, as an address: a name is never looked up)")
    ap.add_argument("--allow-remote", action="store_true",
                    help="send the token to a --host that is not a loopback address (in cleartext: plain HTTP)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token-file", required=True, help="<data>/secrets/token of the server")
    ap.add_argument("--zone", default="zones/zone-001", help="a zone below the server's pack root to validate")
    ap.add_argument("--fingerprint-of", metavar="DEVICE:INODE", help="shell launchers: only fingerprint this POSIX file, offline")
    args = ap.parse_args(argv)
    if args.fingerprint_of is not None:
        if os.name != "posix":
            return 1
        try:
            raw = read_token(args.token_file, expected=args.fingerprint_of)
        except NotItself:
            print("changed")
        except OSError:
            print("read-failed")
        else:
            print("fingerprint:" + hashlib.sha256(raw).hexdigest()[:8] if TOKEN_RE.match(raw) else "invalid")
        return 0
    if not args.allow_remote and not loopback(args.host):
        ap.error(f"--host {args.host!r} is not a loopback address (127.0.0.0/8 or ::1, written as an address: a name "
                 "is never looked up), and the token would go to it in cleartext: nothing was read or sent; give "
                 "--allow-remote to send it there anyway")
    try:
        raw = read_token(args.token_file)
    except NotItself:
        print(f"FAIL {args.token_file} is not a file of its own (a link, a junction or another reparse point, a FIFO, "
              "a device or a directory, or it is in a directory that is a link or a junction): nothing of it was read, "
              "nothing was sent")
        return 1
    except OSError as failure:
        print(f"FAIL {args.token_file} cannot be read ({failure.strerror or type(failure).__name__}): nothing was sent")
        return 1
    if not TOKEN_RE.match(raw):
        print(f"FAIL {args.token_file} holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and -, "
              "with nothing around it, not even a line end): nothing was sent")
        return 1
    token = raw.decode("ascii")

    def send(method: str, path: str, message=None, *, sid=None, auth=True):
        connection = http.client.HTTPConnection(args.host, args.port, timeout=60)
        headers = {"Accept": "application/json, text/event-stream"}
        body = None
        if message is not None:
            body = json.dumps(message).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {token}"
        if sid:
            headers["Mcp-Session-Id"] = sid
            headers["MCP-Protocol-Version"] = PROTOCOL
        try:
            connection.request(method, path, body=body, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.getheader("Mcp-Session-Id"), answer.read()
        finally:
            connection.close()

    failures = 0

    def step(label: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")

    status, _, body = send("GET", "/health", auth=False)
    healthy = status == 200 and body == b"ok\n"
    step("/health", healthy, f"{status} {body.decode('utf-8', 'replace').strip()[:40]}")
    status, _, _ = send("POST", "/mcp", {"jsonrpc": "2.0", "id": 0, "method": "ping"}, auth=False)
    step("a request without the token is refused", status == 401, str(status))
    if not healthy or status != 401:            # not (yet) the server we mean: the token is not sent to it
        print("FAIL stopped before the token was sent: this is not a healthy seed-server")
        return 1
    status, sid, body = send("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "check_server", "version": "1"}}})
    step("initialize", status == 200 and bool(sid), f"{status}, session {'issued' if sid else 'missing'}")
    if not sid:
        return 1
    status, _, _ = send("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid=sid)
    step("notifications/initialized", status == 202, str(status))
    status, _, body = send("POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid=sid)
    names = [tool["name"] for tool in json.loads(body).get("result", {}).get("tools", [])] if status == 200 else []
    step("tools/list", status == 200 and "validate_zone" in names, ", ".join(names))
    status, _, body = send("POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "validate_zone", "arguments": {"path": args.zone}}}, sid=sid)
    result = json.loads(body).get("result", {}) if status == 200 else {}
    found = result.get("structuredContent", {})
    step(f"validate_zone {args.zone}", status == 200 and found.get("ok") is True,
         f"ok={found.get('ok')} zone={found.get('zone_id')}")
    status, _, _ = send("DELETE", "/mcp", sid=sid)
    step("the session ends", status == 200, str(status))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
