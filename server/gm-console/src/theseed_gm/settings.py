"""What a GM console runs with: one JSON file (`deploy/gm-console.example.json`), every key checked, none guessed.

The address is not a setting: the console listens on 127.0.0.1 alone, and whoever may use it arrives through a proxy on
the same host that says who they are (`Tailscale-User-Login`). An empty list of logins or of host names is no start:
there is no mode in which everybody is let in.
"""

from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path

from theseed.core.text import json_nesting_exceeds, safe_line

MAX_CONFIG_BYTES = 64 * 1024
MAX_TITLE = 40
HOST_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[1-9][0-9]{0,4})?\Z")
SOURCE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")
FORMATS = ("markdown", "jsonl")


class ConfigError(ValueError):
    """The configuration cannot be served (the message names the key)."""


@dataclass(frozen=True)
class Source:
    """One read-only record the records page lists: a directory of files or one file, shown as plain text."""

    id: str
    title: str
    path: Path
    format: str


@dataclass(frozen=True)
class Settings:
    data: Path                                  # the seed-server's data directory
    state: Path                                 # the console's own directory: the audit log
    allowed_logins: frozenset[str]
    allowed_hosts: frozenset[str]
    port: int = 8790
    title: str = "營運後台"
    records_title: str = "引擎紀錄"
    timezone: str = "UTC"                       # what the pages show times in, and what "today" is without `server.config`
    health_url: str = "http://127.0.0.1:8765/health"
    server_config: Path | None = None           # the server's server.json: its quotas, its consent version
    logs: Path | None = None                    # the server's log: a file, or a directory of *.log
    version_file: Path | None = None            # one line a deployment writes: what is deployed
    pack: Path | None = None                    # the world pack: zone names, time of day, weather
    backup: Path | None = None                  # a file touched when a backup succeeded, or the directory of backups
    backup_max_age_hours: float = 26.0
    prices: Path | None = None                  # what a token costs (`theseed_gm.prices`); without it, tokens alone
    confinement: str = "refuse"                 # what a start without the unit's limits does: refuse, or warn
    content_turns: int = 5                      # how many of a player's newest turns "view content" gives
    records: tuple[Source, ...] = field(default=())

    @property
    def origins(self) -> frozenset[str]:
        """The origins a write may come from: the allowed hosts, over HTTPS (the proxy ends TLS)."""
        return frozenset(f"https://{host}" for host in self.allowed_hosts)


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ConfigError(f"the key {key!r} is repeated")
        out[key] = value
    return out


def _path(where: str, value) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ConfigError(f"{where} is a path")
    path = Path(value)
    if not path.is_absolute():
        raise ConfigError(f"{where} is an absolute path")
    return path


def _title(where: str, value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TITLE or safe_line(value) != value:
        raise ConfigError(f"{where} is one line of 1 to {MAX_TITLE} characters")
    return value.strip()


def _strings(where: str, value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{where} is a list of strings")
    if not value:
        raise ConfigError(f"{where} is empty: nobody could be let in, so the console does not start")
    return [v.strip() for v in value]


def _health_url(value) -> str:
    """Only this host is ever asked, and never by a name something else could answer for."""
    parts = urllib.parse.urlsplit(value) if isinstance(value, str) else None
    try:
        good = parts is not None and parts.scheme == "http" and ipaddress.ip_address(parts.hostname or "").is_loopback \
            and parts.path == "/health" and not (parts.query or parts.fragment or parts.username) \
            and 1 <= (parts.port or 80) <= 65535
    except ValueError:
        good = False
    if not good:
        raise ConfigError("server.health_url is http://<a loopback address>:<port>/health")
    return value


def _object(where: str, value, keys: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{where or 'the configuration'} is one JSON object")
    unknown = sorted(set(value) - keys)
    if unknown:
        raise ConfigError(f"unknown configuration key {(where + '.' if where else '') + unknown[0]!r}")
    return value


def _within(inner: Path, outer: Path) -> bool:
    inner, outer = inner.resolve(), outer.resolve()
    return inner == outer or outer in inner.parents


def from_dict(given: dict) -> Settings:
    given = _object("", given, {"data", "state", "allowed_logins", "allowed_hosts", "port", "title", "records_title",
                                "timezone", "server", "pack", "backup", "prices", "confinement", "content_turns",
                                "records"})
    for key in ("data", "state", "allowed_logins", "allowed_hosts"):
        if key not in given:
            raise ConfigError(f"{key} is missing")
    out: dict = {"data": _path("data", given["data"]), "state": _path("state", given["state"])}
    if _within(out["state"], out["data"]) or _within(out["data"], out["state"]):
        raise ConfigError("state is a directory of its own: not in data, and data not in it")
    logins = _strings("allowed_logins", given["allowed_logins"])
    if any("*" in v or not v.isascii() or not v.isprintable() or " " in v for v in logins):
        raise ConfigError("allowed_logins holds whole login names, no patterns")
    out["allowed_logins"] = frozenset(v.lower() for v in logins)
    hosts = [v.lower() for v in _strings("allowed_hosts", given["allowed_hosts"])]
    if not all(HOST_RE.match(v) for v in hosts):
        raise ConfigError("allowed_hosts holds host names as the browser sends them (name:port, without a scheme)")
    out["allowed_hosts"] = frozenset(hosts)
    if "port" in given:
        if isinstance(given["port"], bool) or not isinstance(given["port"], int) or not 0 <= given["port"] <= 65535:
            raise ConfigError("port is a number from 0 to 65535")
        out["port"] = given["port"]
    for key in ("title", "records_title"):
        if key in given:
            out[key] = _title(key, given[key])
    if "timezone" in given:
        try:
            if given["timezone"] != "UTC":
                zoneinfo.ZoneInfo(given["timezone"])
        except Exception:                         # noqa: BLE001 - whatever a name that is none provokes
            raise ConfigError("timezone is the name of a time zone this system knows") from None
        out["timezone"] = given["timezone"]
    server = _object("server", given.get("server", {}), {"health_url", "config", "logs", "version_file"})
    if "health_url" in server:
        out["health_url"] = _health_url(server["health_url"])
    for key, name in (("config", "server_config"), ("logs", "logs"), ("version_file", "version_file")):
        if server.get(key) is not None:
            out[name] = _path(f"server.{key}", server[key])
    if given.get("pack") is not None:
        out["pack"] = _path("pack", given["pack"])
    if given.get("prices") is not None:
        out["prices"] = _path("prices", given["prices"])
        if _within(out["prices"], out["data"]):
            raise ConfigError("prices is a file outside data")
    if given.get("backup") is not None:
        backup = _object("backup", given["backup"], {"path", "max_age_hours"})
        out["backup"] = _path("backup.path", backup.get("path"))
        hours = backup.get("max_age_hours", 26.0)
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= 24 * 366:
            raise ConfigError("backup.max_age_hours is a number of hours above 0")
        out["backup_max_age_hours"] = float(hours)
    if "confinement" in given:
        if given["confinement"] not in ("warn", "refuse"):
            raise ConfigError("confinement is warn or refuse")
        out["confinement"] = given["confinement"]
    if "content_turns" in given:
        turns = given["content_turns"]
        if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= 20:
            raise ConfigError("content_turns is a number from 1 to 20")
        out["content_turns"] = turns
    if "records" in given:
        if not isinstance(given["records"], list) or len(given["records"]) > 20:
            raise ConfigError("records is a list of at most 20 sources")
        sources = []
        for n, one in enumerate(given["records"]):
            where = f"records[{n}]"
            one = _object(where, one, {"id", "title", "path", "format"})
            if not isinstance(one.get("id"), str) or not SOURCE_ID_RE.match(one["id"]):
                raise ConfigError(f"{where}.id is lower-case letters, digits and hyphens")
            if one.get("format") not in FORMATS:
                raise ConfigError(f"{where}.format is one of {', '.join(FORMATS)}")
            path = _path(f"{where}.path", one.get("path"))
            if _within(path, out["data"]) or _within(out["data"], path):
                raise ConfigError(f"{where}.path is not in data: a player's records are never a source")
            sources.append(Source(one["id"], _title(f"{where}.title", one.get("title")), path, one["format"]))
        if len({s.id for s in sources}) != len(sources):
            raise ConfigError("two records have one id")
        out["records"] = tuple(sources)
    return Settings(**out)


def read_config(path) -> Settings:
    """The settings of the configuration file at `path` (ConfigError, or the OSError of reading it)."""
    with open(path, "rb") as f:
        raw = f.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"the configuration is larger than {MAX_CONFIG_BYTES // 1024} KiB")
    try:
        text = raw.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("too deep")
        data = json.loads(text, object_pairs_hook=_unique)
    except ConfigError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ConfigError("the configuration is not one JSON document (UTF-8)") from None
    return from_dict(data)
