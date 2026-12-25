"""The bearer token: made on the first start, kept in `<data>/secrets/token`, shown only by its fingerprint.

The token is published through `theseed.fs.SaveRoot` (the directory 0700, the file 0600, never through a link; on
Windows the same through an owner-only DACL) exclusively: it is written whole to a temporary file that gets the name
only if no token is there yet, so of two servers started at once on a new data directory one publishes its token and
the other reads that one back. On every later start it is read back only while it and its directory are the server's
alone (POSIX: owned by the server's user, no permission for group or others; Windows: owned by this user, no access
entry for anyone but the user, SYSTEM and Administrators): a token that others could read, change or replace is not a
secret any more and must never be used again, so the start stops with a TokenError saying so and how to have a new one
made (remove the token file, or the secrets directory when that is the path that is not private: it also holds
`play_key` and, with the play API, the Discord secrets and the support persona, which then go too), never how to make
that one private again. A data directory that is not the server's alone stops the start too, a token made yet or not,
and the advice is to make that directory the server's alone: removing the secrets directory would not help it
(`theseed.fs.NotPrivate.where` says which was refused). The file
holds the token and nothing else (no line end), and it is read back byte for byte, never trimmed: a file with anything
around the token (a line end, a space) or anything that is no token stops the start. So `sha256(<the file>)` is always
the token's fingerprint: what the log and the run scripts print is its first 8 hexadecimal digits, never the token
itself. Requests are compared with it in constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from theseed.fs import NotPrivate, SaveRoot

TOKEN_FILE = "secrets/token"
TOKEN_BYTES = 32                                      # secrets.token_urlsafe(32): 43 characters
TOKEN_RE = re.compile(r"\A[A-Za-z0-9_-]{32,256}\Z")      # the whole file: nothing around the token, not a line end


class TokenError(ValueError):
    """The token file is there but holds no usable token; the message says what to do (never what it holds)."""


def fingerprint(token: str) -> str:
    """The first 8 hexadecimal digits of the token's SHA-256: what may be shown of it."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:8]


def _at_fault(data: SaveRoot, failure: PermissionError) -> str:
    """Which path a read of the token was refused for: what NotPrivate names, or, when the system refused to open one, the
    token when the secrets directory (found private before the token was asked for) lets this process look into it."""
    if isinstance(failure, NotPrivate):
        return failure.where or ""
    try:
        return TOKEN_FILE if data.look(TOKEN_FILE) is not None else "secrets"
    except OSError:
        return "secrets"


def load_or_create(data: SaveRoot) -> tuple[str, bool]:
    """(token, made now): the token of `data` when it is private, or one made and published exclusively when there is
    none yet (another start's, when it published first). TokenError when it is there but not private, or no token."""
    for _ in range(2):
        try:
            raw = data.read_private(TOKEN_FILE, limit=512)
        except FileNotFoundError:
            token = secrets.token_urlsafe(TOKEN_BYTES)
            try:
                data.publish(TOKEN_FILE, token.encode("ascii"))
            except FileExistsError:             # another start published its token first: that one is the token
                continue
            return token, True
        except PermissionError as failure:
            if isinstance(failure, NotPrivate) and failure.where == "":    # the data directory itself: making it
                # private is what helps (a path below it, or one this process cannot even open, is not trusted again)
                raise TokenError("the data directory itself is not private to the server's user "
                                 f"({failure.strerror}): make it the server's alone (owned by the server's user, with "
                                 "no access for its group or others: mode 0700 on Linux and macOS, an access list for "
                                 "that user, SYSTEM and Administrators alone on Windows; the run scripts' --protect-data "
                                 "and -ProtectData do it) and start again") from None
            if _at_fault(data, failure) == TOKEN_FILE:
                raise TokenError(f"{TOKEN_FILE} below the data directory is not private to the server's user "
                                 f"({failure.strerror}), so others may have read or replaced the token and it must never "
                                 "be used again: remove that token file, and the next start makes a new token, private; "
                                 "the rest of the secrets directory (play_key, the Discord secrets, the support "
                                 "persona) is not exposed and stays") from None
            raise TokenError(f"{TOKEN_FILE} below the data directory is not private to the server's user "
                             f"({failure.strerror}), so others may have read or replaced the token and it must never "
                             "be used again: remove the secrets directory below the data directory, and the next start "
                             "makes a new token and a new play_key. It also holds the Discord secrets "
                             "(discord_client_secret, discord_bot_token) and the support persona: put those back (or "
                             "give the Discord secrets in the environment) before starting with the play API, and "
                             "rotate the Discord client secret and bot token at Discord if others could read them") from None
        break
    else:
        raise TokenError(f"{TOKEN_FILE} below the data directory could not be published or read: start again")
    try:
        token = raw.decode("ascii")         # as it is: what the run scripts hash is the file, so the file is the token
    except UnicodeDecodeError:
        token = ""
    if not TOKEN_RE.match(token):
        raise TokenError(f"{TOKEN_FILE} below the data directory holds no usable token (the token alone: 32 to 256 of "
                         "A-Z, a-z, 0-9, _ and -, with nothing around it, not even a line end): remove that token file "
                         "and a new one is made on the next start; the rest of the secrets directory stays")
    return token, False


def matches(given: str | None, token: str) -> bool:
    """Whether the bearer token a request gave is the token, compared in constant time."""
    if given is None:
        return False
    return hmac.compare_digest(given.encode("utf-8", "surrogateescape"), token.encode("ascii"))
