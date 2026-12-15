"""What a seed-server runs with: its roots, where it listens, and its limits.

Defaults first, then the JSON configuration file (`--config FILE`, or `--config-dir DIR` for DIR/server.json when there
is one: what a container's /config holds; keys below, any other key is refused), then the command line. The roots come from the command line only: `--root` is the trusted pack root (read only), `--data` the one
writable directory (the token, later the saves), `--checkout` the repository checkout whose templates and specs are
served.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from theseed.core.numeric import finite_number
from theseed.core.text import json_nesting_exceeds

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_CONFIG_BYTES = 64 * 1024
CONFIG_NAME = "server.json"                 # what --config-dir looks for

#: What a configuration file may set, and the type of each value.
CONFIG_KEYS = {"host": str, "port": int, "max_body_bytes": int, "max_concurrency": int, "max_connections": int,
               "request_timeout_seconds": (int, float), "read_timeout_seconds": (int, float), "max_sessions": int,
               "session_idle_seconds": (int, float), "health_cache_seconds": (int, float),
               "health_timeout_seconds": (int, float), "allowed_origins": list}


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
        data = json.loads(text, parse_constant=_not_json)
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
    return ap


def from_args(args: argparse.Namespace) -> Settings:
    """Settings from parsed arguments: the defaults, then the configuration file, then the options given."""
    settings = Settings(root=args.root, data=args.data, checkout=args.checkout)
    config = args.config
    if config is None and getattr(args, "config_dir", None) is not None:
        candidate = args.config_dir / CONFIG_NAME
        config = candidate if candidate.exists() else None
    if config is not None:
        settings = replace(settings, **read_config(config))
    given = {key: getattr(args, key) for key in ("host", "port", "max_body_bytes", "max_concurrency",
                                                  "request_timeout_seconds") if getattr(args, key) is not None}
    if args.allowed_origins:
        given["allowed_origins"] = tuple(args.allowed_origins)
    return replace(settings, **given).check()
