# Where the legacy command line deliberately differs from main

`tests/compat/run_compat.py` runs the entry points main has (`kernel/runtime/seed_runtime.py`,
`scripts/nexus_convert.py`) with main's arguments against main's example pack and compares what they print with what
main printed (`tests/compat/main/`, captured by `capture_main.py` from the commit in `main/SOURCE`), byte for byte. These
are the only differences, each a deliberate change with its reason; the runner applies each one as a rule and fails when
one no longer changes anything.

- `author-text-as-json`: the world name, the opening line, the place names, a flag's trigger text and the names it needs on stage reach a request as JSON values, as all author text does, so none of them can start a line of a request or pass for an engine section marker.
- `negative-start-minute`: a negative `--start-minute` is a usage error (exit 2), because main computed and printed a state of a minute before the clock starts, which no save and no memory event can hold.
- `no-text-model`: playing without a text model says so in one line and exits 2 before anything is printed, where main printed its banner and then ended with a traceback (exit 1).
- `usage-lists-new-options`: the usage and `--help` list the options added since (`--api-key-env`, `--user-agent`, `--header`) and describe the ones main had; every option main had is still accepted, with the same meaning.

Not differences, because main cannot be run with them: a pack with `personas/` adds the persona rule and blocks to the
writer's request (`seed_runtime.py --dry-run` on such a pack shows them), and `seed play --memory` adds memory blocks;
the boundary probe (`boundary_probe.py`) and the MCP server (`scripts/seed_mcp.py`) do not exist on main, so nothing of
theirs is compared here.
