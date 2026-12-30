# seed-server and Docker

Source: `server/seed-server/src/theseed_server/` (`app.py`, `settings.py`, `token.py`), `server/Dockerfile`,
`server/compose.yaml`, `server/run_linux.sh`, `server/run_mac.sh`, `server/run_windows.ps1`, `server/check_server.py`.
The longer reference, in Chinese, is [`server/README.md`](../../../../server/README.md).

`seed-server` is a skeleton: it serves the MCP tools of [mcp.md](mcp.md) over HTTP (Streamable HTTP, JSON responses)
for one trusted pack root, and reserves `/play` and `/assets` for APIs that are still open RFCs. It has no third-party
dependencies (the standard library's HTTP server); each MCP session runs the same JSON-RPC code as `seed-mcp`, so the
answers are byte for byte the same. The SDK never imports the server.

## Running it without Docker

```bash
sdk/python/dev-install.sh
python -m pip install -e server/seed-server
seed-server --root kernel/runtime/examples/mistweir --data /path/to/seed-data
```

A real start (stderr), then the requests it logged and a SIGTERM:

```text
seed-server: made a new token in <data>/secrets/token (fingerprint e847ce03)
seed-server: serving MCP at http://127.0.0.1:8765/mcp for the pack root kernel/runtime/examples/mistweir
seed-server: 127.0.0.1 GET /health 200
seed-server: 127.0.0.1 POST /mcp 401
seed-server: stopped by signal 15
```

It exited 143. Started again on the same data directory: `seed-server: using the token in <data>/secrets/token
(fingerprint e847ce03)`. A start that cannot happen is one line and exit 2, for example
`seed-server: cannot start: --root 'no-such-pack' cannot be used: not found`.

| Option | Meaning |
| :--- | :--- |
| `--root DIR` | required: the trusted pack root, read only, opened once and held |
| `--data DIR` | required: the one writable directory; the token is `DATA/secrets/token` |
| `--checkout DIR` | the checkout whose templates and specs are served (default: the one the SDK runs from) |
| `--config FILE` / `--config-dir DIR` | JSON settings (`DIR/server.json` when there is one) |
| `--host`, `--port` | default `127.0.0.1` and `8765`; `--port 0` picks a free port |
| `--max-body-bytes`, `--max-concurrency`, `--request-timeout-seconds` | limits (below) |
| `--allow-origin ORIGIN` | an `Origin` a browser page may call from (repeatable; none by default) |

The configuration file takes only `host`, `port`, `max_body_bytes`, `max_concurrency`, `max_connections`,
`request_timeout_seconds`, `read_timeout_seconds`, `max_sessions`, `session_idle_seconds`, `health_cache_seconds`,
`health_timeout_seconds`, `allowed_origins` and `play` (an object: the play API's own settings, off unless its
`enabled` is true; `server/README.md`); options win over the file. Another key: `seed-server: cannot start:
unknown configuration key 'colour' (known: allowed_origins, health_cache_seconds, health_timeout_seconds, host,
max_body_bytes, max_concurrency, max_connections, max_sessions, play, port, read_timeout_seconds,
request_timeout_seconds, session_idle_seconds)`.

## Routes

| Route | Token | Behaviour (real answers) |
| :--- | :--- | :--- |
| `GET /health` | no | `200` `ok` when the pack root audits cleanly (strict), else `503` `fail`: a root with no zone is `fail` on purpose (nothing to serve). With `play.enabled` the pack is judged as the shared world that is played: what only the zones together make impossible fails without `shared_flags` too, and a name that gives somebody away is a warning. Computed at most every `health_cache_seconds` (10), by a worker like any request, waited for at most `health_timeout_seconds` (5), else the last answer is said (`fail` while there is none); `Age` says how old the answer is |
| `POST /mcp` | yes | JSON-RPC; `initialize` returns an `Mcp-Session-Id` header that every later request must send (400 without, 404 unknown or ended); a sent `MCP-Protocol-Version` must be the session's (400); only notifications or responses: `202` |
| `DELETE /mcp` | yes | ends the session named by `Mcp-Session-Id` |
| `GET /mcp` | yes | `405 method not allowed: POST JSON-RPC here (this server opens no event stream)` |
| `/play`, `/play/...` | yes | `501 not implemented: the play API (sessions, turns, cancelling) is an open RFC; see rfcs/` |
| `/assets`, `/assets/...` | yes | `501 not implemented: the asset catalogue and its sources are an open RFC; see rfcs/` |
| anything else | yes | `404 not found` |
| any route but `/health`, without the token | - | `401 a bearer token is required` with `WWW-Authenticate: Bearer realm="seed-server"` |
| a request with an `Origin` not allowed | - | `403 requests from this origin are not allowed`, on every route (`/health` too) and before anything else |

Other refusals of `POST /mcp`: no `Content-Length` 411, over `max_body_bytes` 413 (the body is never read), not
`application/json` 415, an `Accept` that excludes JSON 406, too many requests at once 503 with `Retry-After`.

Framing, on every route: the header block is judged as physical lines while they are read, before the email-style
parser takes them, and so before anything is routed or `Expect: 100-continue` is answered: a line holding a carriage
return is `400 a header line holds a carriage return`; a block that ends at the end of the file without its empty line
is `400 the header block ends at the end of the file, without its empty line`; a line that is no header (no colon, a
space before it, a continuation first: the parser would take it and every line after it for the body; the first line
too, which the parser could take for an envelope) is `400 a line is not a header line`, a name that is no token `400 a
header name is not a token`, a value folded over two lines or holding a control character `400 a header value is
folded or holds a control character`; a request that names no HTTP version (HTTP/0.9 has no header block) is `400 a
request must name its HTTP version`; a header block (every line after the request line, its empty line too) holds at
most 64 KiB in all, and the line that takes it past that is `431 the header block is larger than 65536 bytes`, nothing
past the cap read. Any `Transfer-Encoding` is `411 a Content-Length is required: transfer codings are not accepted`;
more than one `Content-Length`, or one that is not ASCII digits, is `400 a request has at most one Content-Length, of
ASCII digits`; a body sent to `GET`/`HEAD /health` or `DELETE /mcp` is `400 this route takes no request body`. Every
error answer closes the connection, so bytes left unread are never taken for another request. `Expect: 100-continue`
is answered only when the body is about to be read: after the framing, the origin, the token, the route and its
method, the content type, `Accept` and the length all let the request through, and only when there is a body to send;
a request refused before then gets its final answer and no `100`.

## The token

- Made on the first start (`secrets.token_urlsafe(32)`, 43 characters), written whole to a temporary file through
  `SaveRoot` (directory 0700, file 0600; on Windows an owner-only DACL) and published as `DATA/secrets/token` only if
  no token is there yet (`SaveRoot.publish`: a hard link on POSIX, a rename that replaces nothing on Windows). Of two
  servers started at once on a new data directory one token wins; the other start reads it back.
- Reused on every later start only while it is private (`SaveRoot.read_private`): on POSIX the file and `secrets/`
  owned by the server's uid with no permission for group or others (`mode & 077 == 0`); on Windows owned by the current
  user, with no allow entry that lets anyone but the user, SYSTEM and Administrators read or change them. Otherwise
  the start stops (exit 2), without the token, with: `secrets/token below the data directory is not private to the
  server's user (secrets/token: its group or others have permissions on it (mode 0644)), so others may have read or
  replaced the token and it must never be used again: remove that token file, and the next start makes a new token,
  private; ...`. It never offers to make that token private and keep it. When it is `secrets/` that others could get
  into, the way out is to remove the directory, for the token alone would not help. It holds more than the token:
  `play_key` (made anew), and with the play API `discord_client_secret`, `discord_bot_token` and the support persona.
  The message says so: put those back before starting with the play API, and rotate the two Discord secrets at Discord
  if others could read them. When it is the data directory itself that is not the server's alone, a token made yet or not, the
  start stops with `the data directory itself is not private to the server's user (the save directory itself: ...):
  make it the server's alone (...; the run scripts' --protect-data and -ProtectData do it) and start again`: removing
  `secrets/` would not help, and a private token below it is used again once the directory is private.
- The file holds the token alone, without a line end, and is read back byte for byte, never trimmed, so its SHA-256
  is always the fingerprint; the log and the run scripts show its first 8 hex digits and never the token. A file with
  anything around the token (a line end, a space) is refused like one that holds no token (below), and the run scripts
  and `check_server.py` take the file by the same rule: a script prints a fingerprint only for a file that is the token
  alone, so it is always the one the log shows, and any other file is its failure (exit 1, nothing of it shown:
  `run_linux.sh: /path/to/data/secrets/token holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and
  -, with nothing around it, not even a line end), so nothing of it is shown: remove the token file (the rest of
  the secrets directory stays), then stop the server (run_linux.sh down) and start it again, and it makes a new one`). Each of them reads the token once, 257 bytes at
  most, and judges and hashes (or sends) those very bytes. The container writes below the data directory and may have
  put anything at `secrets/` or its token by then, so each reads the file itself: `secrets` must be a directory and the
  token a regular file, neither a link (on Windows, any reparse point); anything else (a link to a file of the host, a
  FIFO, a directory) is its failure (`run_linux.sh: /path/to/data/secrets/token is not a file of its own (it is a link,
  a FIFO, a device or a directory), so nothing of it is read or shown: ...`), with nothing of it, or of what a link
  leads to, read, hashed, shown or sent. The shell scripts read in the `secrets` directory that was looked at, through
  one open file whose device and inode are those of the token that was looked at; `run_windows.ps1` and
  `check_server.py` on Windows read through one handle of the token itself whose final path must be the token's own;
  `check_server.py` on POSIX opens the directory and the token without following a link and without blocking.
- Send it as `Authorization: Bearer <token>`; it is compared in constant time.
- To rotate it, delete the file and restart. A file that holds no usable token stops the start with:
  `secrets/token below the data directory holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and -,
  with nothing around it, not even a line end): remove that token file and a new one is made on the next start; the rest of the
  secrets directory stays`.

## Checking a running server

```bash
python server/check_server.py --token-file /path/to/seed-data/secrets/token
```

```text
ok   /health: 200 ok
ok   a request without the token is refused: 401
ok   initialize: 200, session issued
ok   notifications/initialized: 202
ok   tools/list: list_templates, get_template, get_spec, validate_zone, validate_zone_files, audit_pack, nexus_convert, scaffold_zone
ok   validate_zone zones/zone-001: ok=True zone=zone-001
ok   the session ends: 200
```

Exit 0 only when every step answered as it should. Unless `/health` answered `200 ok` and the request without the token
was refused with `401`, it stops there (`FAIL stopped before the token was sent: this is not a healthy seed-server`),
so the token never goes to something else listening on the port. It reads the token file as the server does, and a
file with anything around the token is refused before any request is made (`FAIL ... holds no usable token (...):
nothing was sent`), as is a token that is a link, a FIFO or a directory, or one in a directory that is a link or a
junction (`FAIL ... is not a file of its own (...): nothing of it was read, nothing was sent`). `--port` (default
8765), `--host` and `--zone` (default `zones/zone-001`) adjust it. The token goes
over plain HTTP, so `--host` (default `127.0.0.1`) must be a loopback address as written: `127.0.0.0/8` or `::1` (an
IPv4-mapped `::ffff:127.x.y.z` too, one pair of brackets allowed), judged by the text alone, so a name, `localhost`
included, is never looked up and never counts. Any other host is refused before the token file is read, a name looked
up or a connection opened (exit 2: `check_server.py: error: --host '192.0.2.1' is not a loopback address (...)`),
unless `--allow-remote` is given. It uses the standard library only.

The log names each request by the client's address, the method, the route (`/mcp`, `/health`, `/play`, `/assets`, or
`(other)`) and the status: never the request target as sent, whose query or path could carry a token. A request whose
handling fails unexpectedly (a fault, not one of its refusals) is answered with `500 internal error: the request could
not be answered`, or its connection closed when its answer was begun already, and the log gets one line naming the
route and the exception's type: never a traceback or the exception's text, either of which may quote the request, and
nothing goes to stderr. A tool or method that fails inside a session is answered with the very error `seed-mcp` gives
(`-32603`, `internal error: <type>`), logged as `a JSON-RPC call failed: <type>` instead of the traceback the stdio
transport writes.

## Limits and known limits

| Setting | Default |
| :--- | ---: |
| `max_body_bytes` | 1 MiB |
| `max_concurrency` (requests worked on at once) | 4 |
| `max_connections` | 64 |
| `request_timeout_seconds` (then `504` and a JSON-RPC error with the request's id) | 30 |
| `read_timeout_seconds` (for the client to send its whole request: a deadline, not a gap between two bytes) | 15 |
| `health_timeout_seconds` (what `/health` waits for an audit before it says the last answer) | 5 |
| `max_sessions` / `session_idle_seconds` | 64 / 3600 |

A request that times out is answered at once, but its work runs to its end (a Python thread cannot be stopped) and
holds its concurrency slot until then; many timeouts at once make new requests get `503`. SIGTERM, SIGINT, SIGHUP
(Windows: Ctrl+Break) stop it: no new request is taken, running ones finish, exit 128 + the signal (143 for SIGTERM).

## Docker

The image (`server/Dockerfile`, built from the repository root) holds the server, the SDK packages it uses
(`theseed-core`, `-fs`, `-pack`, `-world`, `-llm`, `-memory`, `-session`, `-nexus`, `-mcp`) and the templates and specs the tools serve, at
`/opt/the-seed/checkout`:

- base `python:3.11-slim`, pinned by the digest of its multi-platform index; a multi-stage build that installs wheels
  only; from PyPI only the build backend, PyYAML, markdown-it-py and mdurl, each pinned by version and SHA-256
  (`server/requirements-build.txt`, `server/requirements.txt`, fetched with `pip --require-hashes`; PyYAML with a
  hash for amd64 and one for arm64), the packages built without build isolation so nothing else is fetched;
  `compose.yaml` never pulls the image (`pull_policy: never`): the run scripts build it from this checkout;
- runs as `10001:10001` (the Linux and macOS scripts run it as your own uid and gid, so the token is yours, or as
  `SEED_UID:SEED_GID`; the scripts never run it as root);
- read-only root file system, `/tmp` a tmpfs, every capability dropped, `no-new-privileges`, memory capped at 512 MiB
  (no swap beyond it) and processes and threads at 256 (`mem_limit`, `memswap_limit`, `pids_limit`; raise
  `pids_limit` with `max_connections` past about 200), the port published on the host's `127.0.0.1` only;
- `HEALTHCHECK` asks `/health` every 30 seconds: healthy means the mounted pack root audits cleanly. It asks the
  server itself on the container's loopback (`http.client`), never a proxy the container's environment names
  (docker passes its client's proxy settings on), so a proxy can neither answer for a server that is down nor
  hide one that is healthy.

`server/compose.yaml` mounts three host directories, each a long-form bind of an existing absolute path
(`create_host_path: false`: Docker never creates one for you):

| In the container | Host directory (variable) | Mode |
| :--- | :--- | :--- |
| `/packs` | `SEED_PACKS`: the pack root | read only |
| `/config` | `SEED_CONFIG`: may hold `server.json` | read only |
| `/data` | `SEED_DATA`: the token (`secrets/token`) | writable |
| `/erasure` (optional) | `SEED_ERASURE`: the directory of `play.erasure_log` | writable; not mounted unless set |

The `/erasure` mount is in `server/compose.erasure.yaml`, which the run scripts hand compose after `compose.yaml` only
when `SEED_ERASURE` (Windows: `-Erasure` or `SEED_ERASURE`) is set; unset or empty, nothing of it is looked at and
`compose.yaml` alone is used. It holds the erasure log, which must lie outside `<data>` and its backups (RFC-0004
§2.5): `server.json` names `"erasure_log": "/erasure/erasure.log"`. The scripts check it as they check the data
directory (an existing absolute directory without `..` or a control character; neither inside the data directory nor
holding it, nor overlapping packs or config, compared by device and inode or volume and file id; owned by the
container's user on Linux and macOS, by you, SYSTEM or Administrators on Windows, where a junction there is refused;
yours alone, refused with the fix, which `--protect-data`/`-ProtectData` runs). Keep it out of the data directory's
backups, and keep it at least as long as the longest of them.

### The run scripts

```bash
server/run_linux.sh /path/to/packs /path/to/config /path/to/data
server/run_mac.sh /path/to/packs /path/to/config /path/to/data
server/run_linux.sh --protect-data /path/to/packs /path/to/config /path/to/data
server/run_linux.sh --accept-pack-change /path/to/packs /path/to/config /path/to/data
server/run_linux.sh down
```

```powershell
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\path\to\packs -Config C:\path\to\config -Data C:\path\to\data
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\path\to\packs -Config C:\path\to\config -Data C:\path\to\data -ProtectData
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Down
```

`--accept-pack-change` (the pack changed since the world was saved) and `--after-restore TIME` (a backup was put back;
Windows: `-AcceptPackChange`, `-AfterRestore TIME`) are handed to the server for one start alone, through
`compose.options.yaml`: once it is healthy the script starts it again without them, so no restart repeats them.

The directories can also come from `SEED_PACKS`, `SEED_CONFIG` and `SEED_DATA` (arguments win). Each script, in order:

1. **Checks the three mount sources** (four with `SEED_ERASURE`): each must be an absolute path (on Windows one on a drive, `C:\...`) without a
   `..` component and without a control character (U+0000 to U+001F, or U+007F) in any component of the path as given
   or as it resolves (links followed: a shell would drop a trailing line feed and act on another directory, and none of
   them can be shown as it is, so a refused path is not shown), and an existing directory. U+007F is refused with the
   others: no directory name needs it, and NTFS takes it in a name where it takes none of U+0001 to U+001F. Every
   refused or missing one is listed before it stops (exit 2, nothing started):

   ```text
   run_linux.sh: these mount sources are refused (each must be an absolute path without .. or a control character); nothing was started:
     packs: packs is not an absolute path
   run_linux.sh: these mount sources are missing; nothing was started:
     data: /path/to/no-data is not an existing directory
   ```

   The data directory may neither lie inside the pack root or the config directory nor hold one of them, compared by
   what each directory and every directory above it is (device and inode with `stat`; on Windows the volume serial
   number and file id along the final path), never by how it is spelled: a link, a junction, an 8.3 name or another
   mount of the same directory (a bind mount) is that directory still. Through the writable `/data` the container could
   change what it may only read. Only those directories are compared, never what lies below the pack root or the
   config directory: a directory inside one of them that is mounted again on its own somewhere else (a bind mount of
   that directory alone) and given as data is not recognised, so never give one.

   ```text
   run_linux.sh: the data directory /srv/seed and the packs directory /srv/seed/packs overlap: the writable mount may neither lie inside a read-only one nor hold one; nothing was started.
   ```

   The container never runs as root. Linux and macOS run it as your uid and gid, or as `SEED_UID` and `SEED_GID` when
   they are set; neither may be 0, and run as root the script stops unless both are set (`you are root, and the
   container never runs as root: set SEED_UID and SEED_GID ...`). Windows drops `SEED_UID` and `SEED_GID` inherited
   from the environment and sets them itself: `-Uid` and `-Gid` when they are given (not 0), the image's
   `10001:10001` otherwise. Each is 1 to 2147483647 in ASCII digits without a leading zero (the largest Docker takes),
   matched to its very end (a final line feed is no digit), and checked with the port, before anything is looked at:
   Docker would refuse a larger one only after `--protect-data` had changed the data directory (`run_linux.sh:
   SEED_UID must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root), not '99999999999';
   nothing was started.`). Every `docker compose` call of the three scripts names `server/compose.env` as its env file,
   so a `.env` beside `compose.yaml` is never read (it could set the user to root or rename the project). `SEED_PORT`
   must be 1 to 65535 in ASCII digits without a leading zero (8765 when it is unset or empty), checked before the
   mount sources: compose would take `0` for any free port and `080` for 80, and refuse other values only after the
   data directory was changed (`run_linux.sh: SEED_PORT must be a port number from 1 to 65535 (ASCII digits, no leading
   zero), not '080'; nothing was started.`). The stop mode publishes nothing and replaces whatever `SEED_PORT` the
   environment holds with a placeholder. All of these come before anything is changed.

2. **Checks that the data directory is yours alone**, because the token lives there. Linux and macOS refuse a
   directory its group or others may enter or read (`mode & 077`) and print the one command that fixes it. Only a
   mode that `ls -ld` shows as a private directory's counts as private (each letter of its group and others `-`, but
   for `S` and `T`, which let no one in): an `ls` that fails or shows nothing, or a mode it could not read
   (`d?????????`), counts as open. The scripts compare `stat`'s device and inode and read macOS's access list entries
   by themselves, never through `grep`, `head` or `sed`, and a list that cannot be read counts as one that lets others
   in:

   ```text
   run_linux.sh: /path/to/data can be entered or read by its group or by others (drwxr-xr-x), and the token is kept there; nothing was started.
   Make it yours alone with this one command, or run again with --protect-data:
     chmod 700 '/path/to/data'
   ```

   With `--protect-data` the script runs that command first: `run_linux.sh: made /path/to/data yours alone: chmod 700
   '/path/to/data'`. It changes the directory that was looked at, by itself: in a subshell whose working directory it
   is (its device and inode those compared with the other mounts), on `.`, and only while its name still leads to it
   afterwards, since the name is what is mounted; a link or another directory put in its place is neither changed nor
   started (`run_linux.sh: /path/to/data changed while it was being made yours alone (it is not the directory that was
   looked at); nothing was started`). On macOS, where an access control list can let others in without the mode
   showing it, `run_mac.sh` also refuses a data directory whose list has an allow entry (`ls -le`; deny entries alone,
   such as the `everyone deny delete` of a home folder's own folders, let no one in), with `chmod -N '<data>' && chmod
   700 '<data>'`, which `--protect-data` runs the same careful way; a `secrets` folder or token with such a list is
   never repaired, only refused. Before any list is looked at, the Linux and macOS
   scripts require `secrets` to be a directory and its token a regular file, neither a link: a link (to anywhere, or
   to nothing), a FIFO, a device or a directory there is refused too,
   `--protect-data` included, so what a link leads to is never judged, opened or repaired, and a FIFO is never
   opened. A `secrets` folder, or a folder in it, that cannot be listed is not taken for empty: nothing is started. Each of
   the others is refused with the command that deletes the one that is wrong, and no more:
   - the token alone: `rm -rf '<data>/secrets/token'`. The rest of the directory (`play_key`, the Discord secrets, the
     support persona) was not exposed and stays; the next start makes a new token.
   - the `secrets` directory itself: `rm -rf '<data>/secrets'`. The next start makes a new token and a new `play_key`.
     The Discord secrets (`discord_client_secret`, `discord_bot_token`) and the support persona go with it: put them back
     (or give the Discord secrets in the environment) before a start with the play API, and rotate the Discord client
     secret and bot token at Discord if others could read them.

   On Linux an access control list can give others no
   more than the mode's group letters show. On Windows (Docker Desktop, where a file the container writes takes the folder's access list),
   `run_windows.ps1` first refuses a Data folder, `secrets` folder or token that is a junction or a link (any reparse
   point, the data directory itself included: it could send the look, or the repair, anywhere; nothing it leads to is
   read or changed), and one owned by anyone but you, SYSTEM or Administrators (an owner can let anyone in). Then it
   refuses a Data folder, or a `secrets` folder or token already in it, whose access list lets anyone but you, SYSTEM
   and Administrators read or change it (read, write, append, delete or delete a child, change its access list or owner;
   a write-only entry counts too), and names who. The data directory is refused with the `icacls` command that fixes it,
   written with SIDs so it works in any language: `icacls '<data>' /inheritance:r /grant:r '*<your SID>:(OI)(CI)F'
   '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'` (for PowerShell, as every command the script prints: a path in single
   quotes, where a `$` in a name is not expanded; with `/remove:g` for accounts that have entries of the folder's
   own). `-ProtectData` runs that command, for the data directory only and only while it is the directory that was
   looked at: its volume serial number and file id, read of the directory itself (a junction is never followed) before
   anything about it is looked at and found to be those compared with the other mounts, are required again right
   before and right after the `icacls` call, and its owner is looked at once more right before it; another directory
   or a junction put in its place, or an owner given away, is refused and reported. A `secrets` folder or token that is exposed, or owned by someone else, is never repaired:
   `-ProtectData` included, it is refused with the command that deletes the one that is wrong: the secrets directory
   (`Remove-Item -LiteralPath '<data>\secrets' -Recurse -Force`), or the token file alone
   (`Remove-Item -LiteralPath '<data>\secrets\token' -Force`); the next start makes a new token, yours alone.
3. Builds the image from this checkout when `SEED_IMAGE` (default `the-seed/seed-server:0.2.0`) is not there yet.
4. Runs `docker compose -f server/compose.yaml --env-file server/compose.env up -d` (port `SEED_PORT`, default 8765;
   on Windows each path becomes the final path of the directory that was checked, read from an open handle of it
   (links, junctions, 8.3 names and the trailing dots and spaces Windows drops resolved), never the path as given, in
   the `/c/...` form Docker Desktop shares; a final path that holds a control character, that is not on a drive, or
   that holds a name ending with a dot or a space is refused) and waits for the health check. Once the container is healthy it prints the token's
   fingerprint and where to read it. Otherwise (`unhealthy`, or the container gone) it shows nothing of the token,
   which the server may have refused, only where the server's log is, and exits 1:

   ```text
   the server did not become healthy; see its log: docker logs 0123456789abcdef...
   ```

   That is the container's id (one that has ended included), so the command runs in any window. A `docker compose ... logs`
   there first needs `SEED_PACKS`, `SEED_CONFIG` and `SEED_DATA` set, to any absolute path: compose refuses its file without them.

The script's own lines from a full run, with the test suite's stand-in `docker` (no Docker daemon was available
here; docker's own progress lines, on stderr, came in between and are left out):

```text
seed-server: healthy, MCP at http://127.0.0.1:8765/mcp
token fingerprint: 06aea321 (the server's log shows the same)
the token itself is in /path/to/data/secrets/token: read it there and send it as the header 'Authorization: Bearer <token>'
```

It exits 0 only when the container became healthy. **To stop:** `run_linux.sh down`, `run_mac.sh down` or
`run_windows.ps1 -Down` runs `docker compose -f server/compose.yaml --env-file server/compose.env down --remove-orphans`
and prints `seed-server: stopped and removed (docker compose down)`. The compose file's three mount variables are
required, so a bare `docker compose down` fails without them; the stop mode sets placeholders, and works even after the
directories were deleted. `--protect-data` (or `-ProtectData`) does not go with the stop mode. A wrong option:

```text
run_linux.sh: unknown option
usage: run_linux.sh [--protect-data] PACKS CONFIG DATA | run_linux.sh down
```

### Windows PowerShell 5.1

When its output is redirected, Windows PowerShell 5.1 turns every stderr line of a native command into an error
record, and under `$ErrorActionPreference = "Stop"` the first one ends the script; docker writes its progress and
"No such image" to stderr. `run_windows.ps1` therefore runs every native command (docker, icacls) through
`Invoke-Native` or `Get-NativeOutput`, with `Continue` for that call only, and judges success by exit codes alone. What
they pass on is plain text: a record's line is its exception's message, and blank lines are dropped (an error record
made from an empty stderr line would otherwise print as its type name, `System.Management.Automation.RemoteException`).
`server/tests/test_run_scripts.py` runs the three scripts against a stand-in `docker` that writes progress and blank
lines to stderr, and fails if any output contains `RemoteException`; on Windows it runs under `powershell.exe` (5.1),
and under `pwsh` when installed.

### What CI checks

The `docker` job of `.github/workflows/validate.yml` builds the image, checks that a missing mount source and a data
directory others can read both start nothing, starts it with `--protect-data` (the data directory ends up `700`), runs
`python3 server/check_server.py --port "$SEED_PORT" --token-file ...`, prints the compose logs, and stops it with
`server/run_linux.sh down` after deleting the three directories.
