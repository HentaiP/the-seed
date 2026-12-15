# Where the legacy command line deliberately differs from main

`tests/compat/run_compat.py` runs the entry points main has (`kernel/runtime/seed_runtime.py`, `scripts/nexus_convert.py`) with main's arguments against main's example pack and compares what they print with what main printed (`tests/compat/main/`, captured by `capture_main.py` from the commit in `main/SOURCE`), byte for byte.

These are the only differences, each a deliberate change with its reason; the runner applies each one as a rule and fails when one no longer changes anything.

## Requests and options

- `author-text-as-json`: the world name, the opening line, the place names, a flag's trigger text and the names it needs on stage reach a request as JSON values, as all author text does, so none of them can start a line of a request or pass for an engine section marker.
- `negative-start-minute`: a negative `--start-minute` is a usage error (exit 2), because main computed and printed a state of a minute before the clock starts, which no save and no memory event can hold.
- `negative-minutes-per-turn`: a negative `--minutes-per-turn` is a usage error (exit 2), because main accepted it and said that every turn moves the clock that many minutes (`每回合推進 -5 分鐘`), and then moved it by none: its clock took no step below zero.
- `finite-temperature`: a `--temperature` that is not a finite number (`nan`, `inf`, `1e999`) is a usage error (exit 2), because main put it in every request as `NaN` or `Infinity`, which is not JSON.
- `extra-body-checked-at-start`: `--extra-body` is read whenever it is given, a dry run and a command without a model included, and one that is not a JSON object, sets a request field the client sets itself (`model`, `messages`, ...), holds a number JSON cannot carry or repeats a key is a usage error (exit 2), because main read it only once a model was given, then ended in a traceback on one that was not JSON and let one that set such a field replace what the engine sends.
- `base-url-checked-at-start`: whenever a model is given, a dry run included, a `--base-url` with `user:password@` credentials or a `#fragment` in it is a usage error (exit 2), as one that is not an http(s) URL with a host is, and the message does not echo the value, because main took such a URL as it was and ended in a traceback quoting a URL it did refuse.

## Play and usage

- `service-failure-said-as-such`: in play, a turn whose last attempt the model service failed says that the service could not be used (`（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）`), not that the turn broke the world's rules, and the note of a failed call names its kind and status (`HTTPError, HTTP 503`) instead of quoting the service's status line, because a service that is down is no fault of the action, and nothing a service sends is shown on the player's screen.
- `no-text-model`: playing without a text model says so in one line and exits 2 before anything is printed, where main printed its banner and then ended with a traceback (exit 1).
- `unreadable-script`: a `--script` that cannot be read (missing, or not UTF-8) is said in one line and exits 2 before anything is printed, where main printed its banner and then ended with a traceback (exit 1); one larger than 1 MiB is refused the same way, where main read it whole.
- `usage-lists-new-options`: the usage and `--help` list the options added since (`--api-key-env`, `--user-agent`, `--header`) and describe the ones main had. Every option main had is still accepted; the values main took that are refused now are the ones of the exceptions above, and every other value means what it meant on main.

## Not differences, because main cannot be run with them

- A pack with `personas/` adds the persona rule and blocks to the writer's request (`seed_runtime.py --dry-run` on such a pack shows them), and `seed play --memory` adds memory blocks.
- The boundary probe (`boundary_probe.py`) and the MCP server (`scripts/seed_mcp.py`) do not exist on main, so nothing of theirs is compared here.
