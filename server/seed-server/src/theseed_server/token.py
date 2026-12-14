"""The bearer token: made on the first start, kept in `<data>/secrets/token`, shown only by its fingerprint.

The token is written through `theseed.fs.SaveRoot` (the directory 0700, the file 0600, by an atomic replace, never
through a link; on Windows the same through an owner-only DACL) and read back the same way on every later start. The
file holds the token and nothing else (no line end), so `sha256(<the file>)` is the token's fingerprint: what the log
and the run scripts print is its first 8 hexadecimal digits, never the token itself. Requests are compared with it in
constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from theseed.fs import SaveRoot

TOKEN_FILE = "secrets/token"
TOKEN_BYTES = 32                                      # secrets.token_urlsafe(32): 43 characters
TOKEN_RE = re.compile(r"\A[A-Za-z0-9_-]{32,256}\Z")


class TokenError(ValueError):
    """The token file is there but holds no usable token; the message says what to do (never what it holds)."""


def fingerprint(token: str) -> str:
    """The first 8 hexadecimal digits of the token's SHA-256: what may be shown of it."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:8]


def load_or_create(data: SaveRoot) -> tuple[str, bool]:
    """(token, made now): the token of `data`, made (and written privately) when there is none yet."""
    try:
        raw = data.read_bytes(TOKEN_FILE, limit=512)
    except FileNotFoundError:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        data.write_atomic(TOKEN_FILE, token.encode("ascii"))
        return token, True
    try:
        token = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        token = ""
    if not TOKEN_RE.match(token):
        raise TokenError(f"{TOKEN_FILE} below the data directory holds no usable token: remove it and a new one is made "
                         "on the next start")
    return token, False


def matches(given: str | None, token: str) -> bool:
    """Whether the bearer token a request gave is the token, compared in constant time."""
    if given is None:
        return False
    return hmac.compare_digest(given.encode("utf-8", "surrogateescape"), token.encode("ascii"))
