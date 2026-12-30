"""Discord, as the play API's sign-in needs it (RFC-0004 §2.3): an interface the server calls and one implementation.

    discord = HttpDiscord(client_id, guild_id, client_secret, bot_token)
    url = discord.authorize_url(state=..., code_challenge=..., redirect_uri=...)      # scope identify, PKCE S256
    access = discord.exchange_code(code, code_verifier, redirect_uri)                # the user's OAuth2 token
    user_id = discord.current_user(access)                                           # then the token is dropped
    member = discord.guild_member(user_id)                                           # a Member, or None

The server never keeps a user's OAuth2 token, e-mail address or avatar: it asks for the user's id once and drops the
token. Membership is asked with the application's bot credential. Anything Discord cannot answer is `DiscordUnavailable`
(the sign-in fails with `unavailable`; a periodic recheck keeps the last answer); a code Discord refuses is
`DiscordRefused`; `DiscordOverloaded` is an answer of 429 or 5xx, whatever was asked. None says what Discord sent: no message, no URL, no header, nothing that could quote a secret.

The two secrets (the client secret and the bot token) are never in server.json: `load_secrets` reads them from the
environment (`SEED_DISCORD_CLIENT_SECRET`, `SEED_DISCORD_BOT_TOKEN`) or, when a variable is not set, from a file below
the data directory that only the server's user may read (`<data>/secrets/discord_client_secret`,
`<data>/secrets/discord_bot_token`), the file holding the value alone.

Tests use a fake with the same four methods; nothing here is called without a network the deployment gave it.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
API = "https://discord.com/api/v10"
#: Discord asks every API client for a User-Agent of this form; a request without one (Python's default) is refused
#: with 403 in front of the API, so every sign-in would end as `unavailable`.
USER_AGENT = "DiscordBot (https://github.com/waterdolphinkiller/the-seed, 0.1)"
CLIENT_SECRET_VARIABLE = "SEED_DISCORD_CLIENT_SECRET"
BOT_TOKEN_VARIABLE = "SEED_DISCORD_BOT_TOKEN"
CLIENT_SECRET_FILE = "secrets/discord_client_secret"
BOT_TOKEN_FILE = "secrets/discord_bot_token"
SECRET_RE = re.compile(r"\A[!-~]{8,512}\Z")         # visible ASCII, nothing around it
ID_RE = re.compile(r"\A[0-9]{1,24}\Z")
MAX_ANSWER_BYTES = 256 * 1024
NOT_A_MEMBER_CODES = (10007, 10013)            # Discord's JSON error codes Unknown Member and Unknown User
TIMEOUT_SECONDS = 10.0


class DiscordUnavailable(RuntimeError):
    """Discord could not be asked, or its answer could not be used."""


class DiscordOverloaded(DiscordUnavailable):
    """Discord answered 429 or 5xx: it asks to be left alone for a while, whoever is asking."""


class DiscordRefused(RuntimeError):
    """Discord refused the code (expired, used, or not this application's)."""


class SecretsMissing(ValueError):
    """The deployment gave no client secret or bot token (the message names where they are looked for, never a value)."""


@dataclass(frozen=True)
class Member:
    """A guild member as the play API keeps it: the server nickname (or the user's own name when there is none)."""

    display_name: str


class Discord:
    """What the play API asks of Discord. `HttpDiscord` asks discord.com; tests give a fake."""

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        raise NotImplementedError

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> str:
        raise NotImplementedError

    def current_user(self, access_token: str) -> str:
        raise NotImplementedError

    def guild_member(self, user_id: str) -> Member | None:
        raise NotImplementedError


def _secret(environ, variable: str, data, rel: str) -> str | None:
    value = environ.get(variable)
    if value:
        return value if SECRET_RE.match(value) else None
    if data is None:
        return None
    try:
        raw = data.read_private(rel, limit=1024)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except PermissionError:
        raise SecretsMissing(f"<data>/{rel} is not private to the server's user: make it the server's alone (mode "
                             "0600, in a directory of mode 0700)") from None
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return text if SECRET_RE.match(text) else None


def load_secrets(data=None, environ=None) -> tuple[str, str]:
    """(client secret, bot token) from the environment or `<data>/secrets/` (`data`: the data directory's SaveRoot).
    SecretsMissing names what is missing and where it is looked for, never a value."""
    environ = os.environ if environ is None else environ
    client = _secret(environ, CLIENT_SECRET_VARIABLE, data, CLIENT_SECRET_FILE)
    bot = _secret(environ, BOT_TOKEN_VARIABLE, data, BOT_TOKEN_FILE)
    missing = [f"{variable} (or <data>/{rel})" for value, variable, rel in
               ((client, CLIENT_SECRET_VARIABLE, CLIENT_SECRET_FILE), (bot, BOT_TOKEN_VARIABLE, BOT_TOKEN_FILE))
               if value is None]
    if missing:
        raise SecretsMissing("play is enabled but its Discord secrets are not given (or not usable: visible ASCII "
                             "alone): " + ", ".join(missing))
    return client, bot


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HttpDiscord(Discord):
    """discord.com over HTTPS, with no proxy from the environment and no redirect followed."""

    def __init__(self, client_id: str, guild_id: str, client_secret: str, bot_token: str, *,
                 timeout: float = TIMEOUT_SECONDS):
        self.client_id, self.guild_id = client_id, guild_id
        self._client_secret, self._bot_token = client_secret, bot_token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def __repr__(self) -> str:                    # never the secrets
        return f"HttpDiscord(client_id={self.client_id!r}, guild_id={self.guild_id!r})"

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        query = urllib.parse.urlencode({"response_type": "code", "client_id": self.client_id, "scope": "identify",
                                        "state": state, "redirect_uri": redirect_uri,
                                        "code_challenge": code_challenge, "code_challenge_method": "S256"})
        return f"{AUTHORIZE_URL}?{query}"

    def _ask(self, request: urllib.request.Request) -> tuple[int, object]:
        request.add_header("User-Agent", USER_AGENT)
        try:
            with self._opener.open(request, timeout=self.timeout) as answer:
                status, raw = answer.status, answer.read(MAX_ANSWER_BYTES + 1)
        except urllib.error.HTTPError as failure:
            status = failure.code
            try:
                raw = failure.read(MAX_ANSWER_BYTES + 1)
            except Exception:                     # noqa: BLE001 - the body is not needed to judge the status
                raw = b""
            finally:
                failure.close()
        except Exception:                         # noqa: BLE001 - a network failure says nothing worth keeping
            raise DiscordUnavailable("discord could not be reached") from None
        if status == 429 or status >= 500:
            raise DiscordOverloaded("discord is overloaded")
        if len(raw) > MAX_ANSWER_BYTES:
            raise DiscordUnavailable("discord's answer is too large")
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError, RecursionError):
            body = None
        return status, body

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> str:
        form = urllib.parse.urlencode({"client_id": self.client_id, "client_secret": self._client_secret,
                                       "grant_type": "authorization_code", "code": code,
                                       "redirect_uri": redirect_uri, "code_verifier": code_verifier}).encode("ascii")
        status, body = self._ask(urllib.request.Request(
            f"{API}/oauth2/token", data=form, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}))
        if status in (400, 401):
            raise DiscordRefused("discord refused the code")
        token = body.get("access_token") if isinstance(body, dict) else None
        if status != 200 or not isinstance(token, str) or not SECRET_RE.match(token):
            raise DiscordUnavailable("discord did not give a token")
        return token

    def current_user(self, access_token: str) -> str:
        status, body = self._ask(urllib.request.Request(
            f"{API}/users/@me", headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"}))
        user_id = body.get("id") if isinstance(body, dict) else None
        if status != 200 or not isinstance(user_id, str) or not ID_RE.match(user_id):
            raise DiscordUnavailable("discord did not say who the user is")
        return user_id

    def guild_member(self, user_id: str) -> Member | None:
        if not ID_RE.match(user_id):
            raise DiscordUnavailable("not a Discord user id")
        status, body = self._ask(urllib.request.Request(
            f"{API}/guilds/{self.guild_id}/members/{user_id}",
            headers={"Authorization": f"Bot {self._bot_token}", "Accept": "application/json"}))
        code = body.get("code") if isinstance(body, dict) else None
        if status == 404 and code in NOT_A_MEMBER_CODES:
            return None                           # Unknown Member / Unknown User: not in that guild
        # any other 404 (Unknown Guild: the bot is not in it, or the guild id is wrong) is not an answer about the user
        if status != 200 or not isinstance(body, dict):
            raise DiscordUnavailable("discord did not say whether the user is a member")
        user = body.get("user") if isinstance(body.get("user"), dict) else {}
        for name in (body.get("nick"), user.get("global_name"), user.get("username")):
            if isinstance(name, str) and name.strip():
                return Member(name.strip()[:64])
        return Member("")
