"""What a seed-server runs with: its roots, where it listens, and its limits.

Defaults first, then the JSON configuration file (`--config FILE`, or `--config-dir DIR` for DIR/server.json when there
is one: what a container's /config holds; keys below, any other key is refused), then the command line. The roots come from the command line only: `--root` is the trusted pack root (read only), `--data` the one
writable directory (the token, the play API's records and its shared world), `--checkout` the repository checkout whose
templates and specs are served.

`play` (RFC-0004) is one object of its own keys (`PLAY_KEYS`, `RATE_LIMIT_KEYS`, `AUTH_KEYS`, `SUPPORT_KEYS`, `TRAVEL_KEYS`,
`CONSENT_KEYS`; any other is refused):
off unless `enabled`. It holds no secret: the Discord client secret and bot token come from the environment or from
files below `<data>/secrets/` (`theseed_server.play_discord`), the model's key from the environment (the models file,
`--models` or `<config-dir>/models.json`, names the variable, as `seed play --models` does).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from theseed.core.numeric import finite_number
from theseed.core.text import json_nesting_exceeds

from .play_names import plain_text
from .play_outside import has_file_name

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_CONFIG_BYTES = 64 * 1024
CONFIG_NAME = "server.json"                 # what --config-dir looks for

#: What a configuration file may set, and the type of each value.
CONFIG_KEYS = {"host": str, "port": int, "max_body_bytes": int, "max_concurrency": int, "max_connections": int,
               "request_timeout_seconds": (int, float), "read_timeout_seconds": (int, float), "max_sessions": int,
               "session_idle_seconds": (int, float), "health_cache_seconds": (int, float),
               "health_timeout_seconds": (int, float), "allowed_origins": list, "play": dict}
MODELS_NAME = "models.json"                 # what --config-dir looks for as the play API's models file
BUILTIN_RESERVED_NAMES = ("GM", "Admin", "System")


@dataclass(frozen=True)
class RateLimits:
    """RFC-0004 §2.8: optional, off by default. When on, every count is per player (the failed-credential one per client
    address); the turn and support windows are per minute and per day, the day starting at 00:00 in
    `daily_reset_timezone`."""

    enabled: bool = False
    turns_per_minute: int = 6
    turns_per_day: int = 200
    daily_reset_timezone: str = "UTC"
    reads_per_minute: int = 120
    support_per_minute: int = 6
    support_per_day: int = 100
    characters_per_hour: int = 5
    auth_failures_per_minute: int = 20


@dataclass(frozen=True)
class PlayAuth:
    """RFC-0004 §2.3: the Discord application (its id, the guild players must belong to) and the addresses of the
    sign-in: the OAuth2 redirect URI registered with Discord, the web client path a sign-in ends on, and the other pages
    of this site it may end on instead when it is begun with `return_to` (`return_paths`: at most MAX_RETURN_PATHS, each
    a path with an optional query exactly as the browser reads it, `return_path_ok`). No secret."""

    discord_client_id: str | None = None
    discord_guild_id: str | None = None
    redirect_uri: str | None = None
    post_login_path: str | None = None
    return_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlaySupport:
    """The built-in support (客服, RFC-0004 §2.11): `persona_file` is the persona the support model is given, a file of
    the deployment (relative to `<data>/secrets/`, or an absolute path), private to the server's user like a secret;
    it is never in the repository. `display_name` is the name the client shows for support (1 to 24 characters,
    default 客服). Without a persona_file (or without a text model) support is `503 support_unavailable`."""

    persona_file: str | None = None
    display_name: str = "客服"


@dataclass(frozen=True)
class PlayTravel:
    """The travel gate (`POST /play/v1/travel`): `closed_zones` are zone ids of the pack no player may travel to (an
    operator may still move a player there); every other zone is open. A new destination is the first open zone after
    the furthest one a player has been to (zone order: zone ids sorted). `open_zones` are zone ids any player may travel
    to at once, however far they have come; being let into one that way opens nothing after it."""

    closed_zones: tuple[str, ...] = ()
    open_zones: tuple[str, ...] = ()


#: what the consent question asks by default (RFC-0004 §2.18); a deployment words its own in `play.consent.question`
DEFAULT_CONSENT_QUESTION = "可以用你的遊戲資料改善這個世界嗎？"
#: the privacy notice shown with it by default: what is used when they agree, what is kept whether they do or not, and what a
#: deletion leaves; the days are those of the settings (`PlaySettings.consent_notice`)
DEFAULT_CONSENT_NOTICE = (
    "同意後，我們會用這些資料改善敘事、NPC 和任務：你送出的行動、得到的敘事、你和客服的對話。\n"
    "不同意或沒回答就不會用，照樣能玩。隨時可以改；撤回後，從下一輪整理起不再使用。\n"
    "\n"
    "不論是否同意，伺服器都會保存：\n"
    "・行動和敘事：{actions} 天，讓你能接著玩。客服對話：{support} 天。\n"
    "・你對 NPC 說過的話：保存到你要求刪除。\n"
    "・模型用量：{usage} 天。記時間（只到小時）、區域、用途、模型和用量，不記玩家和內容。玩的人少時，仍可能看得出是誰。\n"
    "\n"
    "要刪除紀錄，請找客服或營運者。刪除後仍會保留：\n"
    "・模型用量、你的 Discord ID 和暱稱，以及你在哪一區行動過（不含你說的話）。\n"
    "・角色、故事進度和你見過誰。這三項可以另外要求重置。\n"
    "・備份：依營運者的備份保存期保存，到期輪替後才消失；要求刪除不涵蓋備份。")
CONSENT_QUESTION_MAX = 300
CONSENT_NOTICE_MAX = 2000
CONSENT_VERSION_MAX = 1_000_000


@dataclass(frozen=True)
class PlayConsent:
    """RFC-0004 §2.18: asking each player before their play data is collected to improve the world. Off by default:
    off, nothing is asked and `/me` holds no `consent`; on, `/me.consent` says the player's answer and
    `PUT /play/v1/me/consent` records it. `question` (1 to 300 characters, one line) and `notice` (the privacy notice:
    what is kept, what for, how to have it deleted; 0 to 2000 characters, line feeds allowed) are the deployment's
    words, never a world's name in the repository; `version` is raised when the notice changes, and a player who
    answered an earlier version is asked again (their earlier answer no longer counts)."""

    enabled: bool = False
    question: str = DEFAULT_CONSENT_QUESTION
    notice: str | None = None                      # None: DEFAULT_CONSENT_NOTICE, with the days of the settings
    version: int = 1


#: the most a turn's model calls still running upstream may be, per turn the pool runs (`model_call_factor`)
MAX_MODEL_CALL_FACTOR = 8
#: the least the caps of a player's voided turns may be: below it a bad hour of the server's would hold its players back
LEAST_PER_HOUR = {"voided_turns_per_hour": 10, "refunds_per_hour": 1}
#: the most turns one zone's queue may hold (a queued turn's stream event id is counted down from it)
MAX_ZONE_QUEUE = 999


#: what `play.npc_memory_tier` may say: the tiers of NPCs that remember players (one that does not is no default to set,
#: and WORLD_UNIQUE is for the few a persona names)
NPC_MEMORY_TIERS = ("COMPANION", "VENDOR")


@dataclass(frozen=True)
class PlaySettings:
    """RFC-0004 §2.13, and two keys of the world clock the server moves (RFC-0003: the clock is the server's):
    `world_clock_seconds` (how often) and `world_clock_minutes` (by how many world minutes; 0 leaves it still)."""

    enabled: bool = False
    max_body_bytes: int = 8192
    max_running_turns: int = 4
    model_call_factor: int = 2
    zone_queue_max: int = 32
    queue_timeout_seconds: float = 120.0
    turn_timeout_seconds: float = 90.0
    max_streams: int = 32
    max_streams_per_player: int = 2
    session_idle_seconds: float = 86400.0
    session_max_seconds: float = 604800.0
    member_recheck_seconds: float = 21600.0
    action_retention_days: int = 30
    support_retention_days: int = 30
    usage_retention_days: int = 400             # of the model usage (`play_usage`): counts, by the hour and the zone
    reserved_names: tuple[str, ...] = ()
    trusted_proxies: tuple[str, ...] = ()
    world_clock_seconds: float = 60.0
    world_clock_minutes: int = 1
    #: read for the configurations that still hold it, and without effect: what a turn says is compared with no
    #: player's name (RFC-0003 §2.4); a start says so
    name_guard_window: int | None = None
    #: the memory tier of every NPC of the pack that has no persona file (a persona's own tier stands): NPC_MEMORY_TIERS,
    #: or None: such an NPC is AMBIENT and remembers nothing (systems/CORE_MECHANICS_SPEC.md §3)
    npc_memory_tier: str | None = None
    #: RFC-0004 §2.5, §2.12: the file, outside <data> and its backups, where each completed deletion and character
    #: reset, and each consent to data collection withdrawn (RFC-0004 §2.18), is noted (player id, kind, time) for a
    #: manual rollback to redo (`seed-server --after-restore`)
    erasure_log: str | None = None
    #: RFC-0004 §2.5, always on: how many turns of one player may be voided an hour (and as many support messages fail)
    #: before no more are taken, and how many of them give back what the rate limits counted
    voided_turns_per_hour: int = 60
    refunds_per_hour: int = 10
    rate_limits: RateLimits = field(default_factory=RateLimits)
    auth: PlayAuth = field(default_factory=PlayAuth)
    support: PlaySupport = field(default_factory=PlaySupport)
    travel: PlayTravel = field(default_factory=PlayTravel)
    consent: PlayConsent = field(default_factory=PlayConsent)

    @property
    def max_model_calls(self) -> int:
        """Turn model calls that may run upstream at once, server-wide, those a cancelled or timed-out turn gave up on
        included (they run on until the model answers): `model_call_factor` times `max_running_turns`."""
        return self.model_call_factor * self.max_running_turns

    def consent_notice(self) -> str:
        """The notice a player reads: the deployment's own, or the default one with the days that are kept here."""
        if self.consent.notice is not None:
            return self.consent.notice
        return DEFAULT_CONSENT_NOTICE.format(actions=self.action_retention_days, support=self.support_retention_days, usage=self.usage_retention_days)

    def check(self) -> "PlaySettings":
        for name in ("max_body_bytes", "max_running_turns", "zone_queue_max", "max_streams", "max_streams_per_player",
                     "action_retention_days", "support_retention_days", "usage_retention_days"):
            if getattr(self, name) < 1:
                raise ValueError(f"play.{name} must be at least 1")
        for name in ("queue_timeout_seconds", "turn_timeout_seconds", "session_idle_seconds", "session_max_seconds",
                     "member_recheck_seconds", "world_clock_seconds"):
            value = getattr(self, name)
            if not finite_number(value) or value <= 0:
                raise ValueError(f"play.{name} must be a positive number of seconds")
        for name, least in LEAST_PER_HOUR.items():
            if getattr(self, name) < least:
                raise ValueError(f"play.{name} must be at least {least}")
        if not 1 <= self.model_call_factor <= MAX_MODEL_CALL_FACTOR:
            raise ValueError(f"play.model_call_factor must be from 1 to {MAX_MODEL_CALL_FACTOR}")
        for name in TRAVEL_KEYS:
            zones = getattr(self.travel, name)
            if not isinstance(zones, tuple) or not all(isinstance(z, str) and z.strip() for z in zones):
                raise ValueError(f"play.travel.{name} is a list of zone ids")
        if self.npc_memory_tier is not None and self.npc_memory_tier not in NPC_MEMORY_TIERS:
            raise ValueError(f"play.npc_memory_tier is {' or '.join(NPC_MEMORY_TIERS)} (leave it out: an NPC without a "
                             "persona file remembers nothing)")
        if self.zone_queue_max > MAX_ZONE_QUEUE:
            raise ValueError(f"play.zone_queue_max must be at most {MAX_ZONE_QUEUE}")
        persona = self.support.persona_file
        if persona is not None and (not isinstance(persona, str) or not persona.strip() or "\x00" in persona):
            raise ValueError("play.support.persona_file is a file name below <data>/secrets/ or an absolute path")
        display_name = self.support.display_name
        if not isinstance(display_name, str) or not display_name.strip() or len(display_name) > 24:
            raise ValueError("play.support.display_name must be 1 to 24 characters")
        consent = self.consent
        if not isinstance(consent, PlayConsent) or not isinstance(consent.enabled, bool):
            raise ValueError("play.consent is the consent settings")
        if not isinstance(consent.question, str) \
                or plain_text(consent.question, max_chars=CONSENT_QUESTION_MAX, newlines=False) is None:
            raise ValueError(f"play.consent.question must be 1 to {CONSENT_QUESTION_MAX} characters of plain text on "
                             "one line")
        notice = self.consent_notice()
        if not isinstance(notice, str) or notice.strip() \
                and plain_text(notice, max_chars=CONSENT_NOTICE_MAX) is None:
            raise ValueError(f"play.consent.notice must be at most {CONSENT_NOTICE_MAX} characters of plain text "
                             "(line feeds allowed)")
        if isinstance(consent.version, bool) or not isinstance(consent.version, int) \
                or not 1 <= consent.version <= CONSENT_VERSION_MAX:
            raise ValueError(f"play.consent.version must be from 1 to {CONSENT_VERSION_MAX}")
        log = self.erasure_log
        if log is not None and (not isinstance(log, str) or not log.strip() or "\x00" in log
                                or not Path(log).is_absolute() or not has_file_name(log)):
            raise ValueError("play.erasure_log is an absolute path of a file outside <data> and its backups")
        if self.world_clock_minutes < 0:
            raise ValueError("play.world_clock_minutes must not be negative")
        if self.session_idle_seconds > self.session_max_seconds:
            raise ValueError("play.session_idle_seconds must be at most play.session_max_seconds")
        for name in self.reserved_names:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("play.reserved_names is a list of names")
        for address in self.trusted_proxies:
            try:
                ipaddress.ip_address(address)
            except ValueError:
                raise ValueError("play.trusted_proxies is a list of IP addresses") from None
        limits = self.rate_limits
        for f in fields(RateLimits):
            if f.name not in ("enabled", "daily_reset_timezone") and getattr(limits, f.name) < 1:
                raise ValueError(f"play.rate_limits.{f.name} must be at least 1")
        if limits.daily_reset_timezone != "UTC":
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(limits.daily_reset_timezone)
            except Exception:                 # noqa: BLE001 - an unknown zone, or no time zone database
                raise ValueError("play.rate_limits.daily_reset_timezone is not a time zone this system knows") from None
        paths = self.auth.return_paths
        if not isinstance(paths, tuple) or len(paths) > MAX_RETURN_PATHS:
            raise ValueError(f"play.auth.return_paths is a list of at most {MAX_RETURN_PATHS} paths of this site")
        for number, path in enumerate(paths, 1):
            if not return_path_ok(path):
                raise ValueError(f"play.auth.return_paths: entry {number} is not a page of this site as it must be written: "
                                 f"at most {MAX_RETURN_PATH_CHARS} characters, a path (/...) of letters, digits and - _ . ~, "
                                 "without // or a . or .. segment and not below /play, /mcp or /health, then at most one "
                                 "?name=value&... of the same characters, each name once and none of code, state and "
                                 "login_error")
        if self.enabled:
            auth = self.auth
            for name in ("discord_client_id", "discord_guild_id"):
                value = getattr(auth, name)
                if not isinstance(value, str) or not value.isascii() or not value.isdigit():
                    raise ValueError(f"play.auth.{name} is required when play is enabled (a Discord id: digits)")
            uri = auth.redirect_uri
            if not isinstance(uri, str) or not (uri.startswith("https://") or _loopback_http(uri)) \
                    or any(c in uri for c in "#\x00 \t\r\n") or not _has_host(uri):
                raise ValueError("play.auth.redirect_uri is required when play is enabled: an https:// URL (http:// "
                                 "only on the loopback), without a fragment")
            path = auth.post_login_path
            if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or "?" in path \
                    or "#" in path or "\\" in path or any(not 33 <= ord(c) <= 126 for c in path):
                raise ValueError("play.auth.post_login_path is required when play is enabled: a path of this site "
                                 "(/...), without a query or a fragment")
        return self


MAX_RETURN_PATHS, MAX_RETURN_PATH_CHARS = 16, 256
RETURN_PATH_RE = re.compile(r"(?P<path>(?:/[A-Za-z0-9_.~-]*)+)(?:\?(?P<query>[A-Za-z0-9_.~=&-]+))?")
RETURN_PAIR_RE = re.compile(r"([A-Za-z0-9_.~-]+)=[A-Za-z0-9_.~-]*")
#: what the sign-in itself puts in, or reads from, a query
RETURN_NAMES_TAKEN = {"code", "state", "login_error"}
#: where this server answers itself: nothing below is a page a sign-in could end on
RETURN_PATHS_TAKEN = ("/play", "/mcp", "/health")


def return_path_ok(path) -> bool:
    """Whether an entry of `play.auth.return_paths` is a page of this site whatever reads it (RFC-0004
    §2.3): so few characters, and none that is written another way, that what is written here is what a browser makes of
    it. One path of plain segments (no `//`, no `.` or `..`) that is none of the server's own (RETURN_PATHS_TAKEN), and at
    most one query of `name=value` pairs, each name once and none the sign-in uses. That it is a page, open to everyone,
    is the operator's to see to."""
    found = RETURN_PATH_RE.fullmatch(path) if isinstance(path, str) and len(path) <= MAX_RETURN_PATH_CHARS else None
    if found is None or "//" in path or {".", ".."} & set(found["path"].split("/")):
        return False
    if any(found["path"] == taken or found["path"].startswith(taken + "/") for taken in RETURN_PATHS_TAKEN):
        return False
    if found["query"] is None:
        return True
    pairs = [RETURN_PAIR_RE.fullmatch(pair) for pair in found["query"].split("&")]
    names = [pair[1] for pair in pairs if pair is not None]
    return len(names) == len(pairs) == len(set(names)) and not RETURN_NAMES_TAKEN & set(names)


def _has_host(uri: str) -> bool:
    import urllib.parse
    try:
        parts = urllib.parse.urlsplit(uri)
        parts.port                                  # a port that is not a number is refused here
        return bool(parts.hostname)
    except ValueError:
        return False


def _loopback_http(uri: str) -> bool:
    """Whether `uri` is http:// on the loopback alone: its host is 127.0.0.1, localhost or [::1] (any case, a port or a
    path after it), and nobody stands before the host (`http://localhost:pass@evil.example` is evil.example: `urlsplit`
    says whose it is, not the start of the string). A trailing dot, a backslash, another address of the range and a
    host merely starting with the loopback name are no."""
    import urllib.parse
    if "\\" in uri:
        return False
    try:
        parts = urllib.parse.urlsplit(uri)
        hostname = parts.hostname
    except ValueError:
        return False
    if parts.scheme != "http" or not hostname or parts.username is not None or parts.password is not None \
            or "@" in parts.netloc:
        return False
    return hostname.lower() in ("127.0.0.1", "localhost", "::1")


#: What `play` may hold, and the type of each value (a number of seconds may be an integer or a fraction).
PLAY_KEYS = {"enabled": bool, "max_body_bytes": int, "max_running_turns": int, "zone_queue_max": int,
             "queue_timeout_seconds": (int, float), "turn_timeout_seconds": (int, float), "max_streams": int,
             "max_streams_per_player": int, "model_call_factor": int, "travel": dict, "session_idle_seconds": (int, float), "session_max_seconds": (int, float),
             "member_recheck_seconds": (int, float), "action_retention_days": int, "support_retention_days": int,
             "usage_retention_days": int,
             "reserved_names": list, "trusted_proxies": list, "world_clock_seconds": (int, float),
             "world_clock_minutes": int, "name_guard_window": int, "npc_memory_tier": str, "erasure_log": str,
             "voided_turns_per_hour": int, "refunds_per_hour": int, "rate_limits": dict, "auth": dict,
             "support": dict, "consent": dict}
RATE_LIMIT_KEYS = {"enabled": bool, "turns_per_minute": int, "turns_per_day": int, "daily_reset_timezone": str,
                   "reads_per_minute": int, "support_per_minute": int, "support_per_day": int,
                   "characters_per_hour": int, "auth_failures_per_minute": int}
AUTH_KEYS = {"discord_client_id": str, "discord_guild_id": str, "redirect_uri": str, "post_login_path": str, "return_paths": list}
SUPPORT_KEYS = {"persona_file": str, "display_name": str}
TRAVEL_KEYS = {"closed_zones": list, "open_zones": list}
CONSENT_KEYS = {"enabled": bool, "question": str, "notice": str, "version": int}
#: Keys a play object never holds: secrets belong to the deployment's secret mechanism (RFC-0004 §2.13).
SECRET_KEYS = {"discord_client_secret", "client_secret", "discord_bot_token", "bot_token", "token", "secret"}


def _typed(where: str, data: dict, keys: dict) -> dict:
    out = {}
    for key, value in data.items():
        kind = keys.get(key)
        if kind is None:
            if isinstance(key, str) and key.lower() in SECRET_KEYS:
                raise ValueError(f"{where}{key} is a secret: it is never written in server.json (give it through the "
                                 "environment or a file below <data>/secrets/)")
            raise ValueError(f"unknown configuration key {where}{key!r} (known: {', '.join(sorted(keys))})")
        if kind is not bool and isinstance(value, bool) or not isinstance(value, kind):
            raise ValueError(f"configuration key {where}{key!r} has the wrong type")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"configuration key {where}{key!r} must be finite")
        out[key] = value
    return out


def play_from_config(data: dict) -> PlaySettings:
    """The play settings a configuration's `play` object sets (ValueError naming the first key that is not one)."""
    values = _typed("play.", data, PLAY_KEYS)
    if "rate_limits" in values:
        values["rate_limits"] = RateLimits(**_typed("play.rate_limits.", values["rate_limits"], RATE_LIMIT_KEYS))
    if "auth" in values:
        auth = _typed("play.auth.", values["auth"], AUTH_KEYS)
        if "return_paths" in auth:
            if not all(isinstance(v, str) for v in auth["return_paths"]):
                raise ValueError("play.auth.return_paths is a list of strings")
            auth["return_paths"] = tuple(auth["return_paths"])
        values["auth"] = PlayAuth(**auth)
    if "support" in values:
        values["support"] = PlaySupport(**_typed("play.support.", values["support"], SUPPORT_KEYS))
    if "travel" in values:
        travel = _typed("play.travel.", values["travel"], TRAVEL_KEYS)
        values["travel"] = PlayTravel(**{name: tuple(zones) for name, zones in travel.items()})
    if "consent" in values:
        consent = _typed("play.consent.", values["consent"], CONSENT_KEYS)
        for key in ("question", "notice"):              # kept as it is shown: NFC, CR LF as LF, stripped
            if key in consent:
                consent[key] = unicodedata.normalize("NFC", consent[key]).replace("\r\n", "\n").strip()
        values["consent"] = PlayConsent(**consent)
    for key in ("reserved_names", "trusted_proxies"):
        if key in values:
            if not all(isinstance(v, str) for v in values[key]):
                raise ValueError(f"play.{key} is a list of strings")
            values[key] = tuple(values[key])
    return PlaySettings(**values)


@dataclass(frozen=True)
class Settings:
    """Everything the server needs to start. The limits bound what one client can make it do."""

    root: Path
    data: Path
    checkout: Path | None = None
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    max_body_bytes: int = 1_048_576            # one JSON-RPC message, as the stdio transport allows
    max_concurrency: int = 4                   # requests worked on at once; more get 503
    max_connections: int = 64                  # connections held open at once; more are closed at once
    request_timeout_seconds: float = 30.0      # how long a request may run before it is answered with a timeout
    read_timeout_seconds: float = 15.0         # how long a client may take to send its whole request
    max_sessions: int = 64                     # MCP sessions held at once
    session_idle_seconds: float = 3600.0       # a session unused this long is ended
    health_cache_seconds: float = 10.0         # /health audits the pack at most this often
    health_timeout_seconds: float = 5.0        # /health waits at most this long for an audit, then says the last answer
    allowed_origins: tuple[str, ...] = field(default_factory=tuple)
    play: PlaySettings = field(default_factory=PlaySettings)
    models: Path | None = None                 # the play API's models file (theseed.llm's format), when there is one
    accept_pack_change: bool = False           # the play API opens a shared world whose pack changed (an operator's yes)
    #: the play API after a manual rollback (RFC-0004 §2.5): when the backup put back began (seconds since the epoch);
    #: before listening, every session ends, the commands put back are dropped and the deletions and resets the erasure
    #: log noted since then are done again
    after_restore: float | None = None
    #: do what `after_restore` asks and end, serving nobody (`app.restore_only`)
    restore_only: bool = False

    def check(self) -> "Settings":
        """The settings when every value is usable, else ValueError naming the first that is not."""
        try:
            ipaddress.ip_address(self.host)
        except ValueError:
            raise ValueError(f"host must be an IP address, not {self.host!r}") from None
        if not 0 <= self.port <= 65535:
            raise ValueError("port must be from 0 to 65535")
        for name in ("max_body_bytes", "max_concurrency", "max_connections", "max_sessions"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        for name in ("request_timeout_seconds", "read_timeout_seconds", "session_idle_seconds", "health_cache_seconds",
                     "health_timeout_seconds"):
            value = getattr(self, name)
            if not finite_number(value) or value <= 0:
                raise ValueError(f"{name} must be a positive number of seconds")
        if self.max_connections < self.max_concurrency:
            raise ValueError("max_connections must be at least max_concurrency")
        for origin in self.allowed_origins:
            if not isinstance(origin, str) or not origin.startswith(("http://", "https://")) or origin.endswith("/"):
                raise ValueError("an allowed origin is scheme://host[:port], with no path")
        if not isinstance(self.play, PlaySettings):
            raise ValueError("play must be the play settings")
        self.play.check()
        if self.play.enabled:                     # RFC-0004 §2.13: what needs the server's settings and play's both
            if not self.allowed_origins:
                raise ValueError("allowed_origins must name the web client's origin when play is enabled: without one "
                                 "every POST and DELETE of a player is refused")
            if self.play.max_streams >= self.max_connections:
                raise ValueError("play.max_streams must be less than max_connections: streams would take every "
                                 "connection of the server")
        if self.play.erasure_log is not None:
            log, data = Path(self.play.erasure_log).resolve(), Path(self.data).resolve()
            if log == data or data in log.parents:
                raise ValueError("play.erasure_log must be outside <data> (a backup of <data> must not hold it)")
        if self.after_restore is not None:
            if not finite_number(self.after_restore) or self.after_restore < 0:
                raise ValueError("--after-restore is the time the backup put back began")
            if not self.play.enabled or self.play.erasure_log is None:
                raise ValueError("--after-restore needs the play API enabled with play.erasure_log, the record of the "
                                 "deletions and resets to do again")
        if self.restore_only and self.after_restore is None:
            raise ValueError("--restore-only does what --after-restore TIME asks and ends: give it the time too")
        return self


def read_config(path: Path) -> dict:
    """The settings a configuration file sets (ValueError when it is not one JSON object of known keys)."""
    with open(path, "rb") as f:
        raw = f.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError(f"the configuration is larger than {MAX_CONFIG_BYTES // 1024} KiB")
    try:
        text = raw.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("nesting is too deep")
        from .play_store import _unique
        data = json.loads(text, parse_constant=_not_json, object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("the configuration is not one JSON document (UTF-8)") from None
    if not isinstance(data, dict):
        raise ValueError("the configuration is one JSON object")
    out = {}
    for key, value in data.items():
        kind = CONFIG_KEYS.get(key)
        if kind is None:
            raise ValueError(f"unknown configuration key {key!r} (known: {', '.join(sorted(CONFIG_KEYS))})")
        if isinstance(value, bool) or not isinstance(value, kind):
            raise ValueError(f"configuration key {key!r} has the wrong type")
        if key == "allowed_origins":
            if not all(isinstance(v, str) for v in value):
                raise ValueError("allowed_origins is a list of strings")
            value = tuple(value)
        if key == "play":
            value = play_from_config(value)
        out[key] = value
    return out


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="seed-server", description="The Seed server: MCP over HTTP (Streamable HTTP, JSON "
                                                                 "responses) for one trusted pack root")
    ap.add_argument("--root", type=Path, required=True, help="the trusted pack root (read only)")
    ap.add_argument("--data", type=Path, required=True,
                    help="the one writable directory: the token is kept in DATA/secrets/token")
    ap.add_argument("--checkout", type=Path, help="the repository checkout whose templates and specs are served "
                                                  "(default: the checkout the SDK runs from)")
    config = ap.add_mutually_exclusive_group()
    config.add_argument("--config", type=Path, help="a JSON file of settings (host, port and the limits)")
    config.add_argument("--config-dir", type=Path, help="a directory whose server.json, when there is one, is --config")
    ap.add_argument("--host", help=f"the address to listen on (default {DEFAULT_HOST})")
    ap.add_argument("--port", type=int, help=f"the port to listen on (default {DEFAULT_PORT}; 0 picks a free one)")
    ap.add_argument("--max-body-bytes", type=int)
    ap.add_argument("--max-concurrency", type=int)
    ap.add_argument("--request-timeout-seconds", type=float)
    ap.add_argument("--allow-origin", action="append", dest="allowed_origins",
                    help="an Origin a browser page may call from (repeatable; none by default)")
    ap.add_argument("--models", type=Path, help="the play API's models file (the format of `seed play --models`; "
                                                "default: <config-dir>/models.json when there is one)")
    ap.add_argument("--after-restore", metavar="TIME", type=_backup_time,
                    help="the play API after a manual rollback: TIME (RFC 3339, e.g. 2026-12-20T03:00:00Z) is when the "
                         "backup that was put back began; before listening, every session ends, the operator commands "
                         "put back are dropped, and the deletions and character resets play.erasure_log noted since "
                         "TIME are done again")
    ap.add_argument("--restore-only", action="store_true",
                    help="with --after-restore: do that and end, without listening (exit code 0 once all of it is done, 2 when "
                         "it is not: give the same command again): nobody plays before the restore was looked over")
    ap.add_argument("--accept-pack-change", action="store_true",
                    help="the play API: open the shared world although its world pack changed since it was saved (the "
                         "start without it lists the changes; give it once, after checking them)")
    return ap


def _backup_time(text: str) -> float:
    """An RFC 3339 time with its offset (`Z` or `+08:00`), as seconds since the epoch."""
    import datetime
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt](?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-5][0-9])?", text):
            raise ValueError("not RFC 3339")
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError("TIME is an RFC 3339 time with its offset, e.g. 2026-12-20T03:00:00Z") from None
    if when.tzinfo is None:
        raise argparse.ArgumentTypeError("TIME needs its offset (Z, or +08:00)")
    return when.timestamp()


def from_args(args: argparse.Namespace) -> Settings:
    """Settings from parsed arguments: the defaults, then the configuration file, then the options given."""
    settings = Settings(root=args.root, data=args.data, checkout=args.checkout)
    config = args.config
    if config is None and getattr(args, "config_dir", None) is not None:
        candidate = args.config_dir / CONFIG_NAME
        config = candidate if candidate.exists() else None
    models = getattr(args, "models", None)
    if models is None and getattr(args, "config_dir", None) is not None:
        candidate = args.config_dir / MODELS_NAME
        models = candidate if candidate.exists() else None
    if models is not None:
        settings = replace(settings, models=models)
    if config is not None:
        settings = replace(settings, **read_config(config))
    given = {key: getattr(args, key) for key in ("host", "port", "max_body_bytes", "max_concurrency",
                                                  "request_timeout_seconds") if getattr(args, key) is not None}
    if args.allowed_origins:
        given["allowed_origins"] = tuple(args.allowed_origins)
    if getattr(args, "accept_pack_change", False):
        given["accept_pack_change"] = True
    if getattr(args, "after_restore", None) is not None:
        given["after_restore"] = args.after_restore
    if getattr(args, "restore_only", False):
        given["restore_only"] = True
    return replace(settings, **given).check()
