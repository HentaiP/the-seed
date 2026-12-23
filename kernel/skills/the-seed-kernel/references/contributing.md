# Contributing code to the SDK

What a change must keep true, and how to show that it does. The general contribution guide (roles, the PR checklist,
AI disclosure) is [`CONTRIBUTING.md`](../../../../CONTRIBUTING.md) with [`AI_COLLABORATION.md`](../../../../AI_COLLABORATION.md);
this page is the SDK's part.

## Where things are

```text
sdk/python/<distribution>/src/theseed/<package>/   the eleven SDK packages (see sdk-api.md)
sdk/python/tests/test_*.py                         the SDK tests, one file per concern, each run on its own
sdk/python/dev-install.sh, dev-install.ps1         editable install of every package, in dependency order
sdk/python/check_install.sh                        the install check (two fresh virtual environments)
kernel/runtime/seed_runtime.py, boundary_probe.py  the compatibility entry points (no install needed)
kernel/runtime/test_seed_runtime.py, test_boundary_probe.py   the runtime and probe suites
kernel/runtime/examples/mistweir/                  the example pack every suite and the golden turns use
scripts/seed_mcp.py, scripts/test_seed_mcp.py      the MCP entry point and its suite
scripts/validate_world.py, nexus_convert.py, generate_nexus_card.py   repository checks and tools
server/                                            seed-server, its image, compose file, run scripts and tests
tests/golden/                                      golden turns: run_golden.py, scenarios.py, adapter.py, mistweir/*.json
tests/compat/                                      the legacy command line against main: run_compat.py, cases.py, scripted_model.py, capture_main.py, EXCEPTIONS.md, main/
templates/                                         the templates packs are written from
kernel/skills/the-seed-kernel/                     this skill (tested by sdk/python/tests/test_skill_docs.py)
.github/workflows/validate.yml                     CI
```

The entry points in `kernel/runtime/` and `scripts/` add `sdk/python/*/src` to `sys.path` themselves, keep their old
options and output, and re-export the names older callers import; `seed <subcommand>` runs the same code and prints the
same bytes.

## The rules a change must keep

1. **Dependency direction.** The graph in [sdk-api.md](sdk-api.md) is one-way. `core` does no IO. `theseed.fs` is
   the only package that opens files and the only one that uses descriptor-relative calls or `ctypes`, `msvcrt`,
   `_winapi`, `winreg`, `fcntl`. Signals are named only in `theseed.cli.signals` and `theseed.mcp.stdio`. Each
   `pyproject.toml` declares the siblings its package imports, at `==0.2.0`. No SDK module imports the server.
   `sdk/python/tests/test_import_direction.py` checks all of it from the source (a relative import resolved as Python
   resolves it; a builtin `open()` or a path's `read_text()` outside `theseed.fs` is caught: read a file the user
   names with `theseed.fs.read_named`).
2. **Dependencies.** The SDK uses the standard library, PyYAML and markdown-it-py (`theseed-pack` alone); nothing else,
   and a new one goes into `THIRD_PARTY.md`. The server has no third-party dependency of its own. All packages carry one version, and `the-seed` pins each with `==` (tested).
3. **One HTTP client.** Every request to a model service goes through `theseed.llm.client.Endpoint`: the configured
   endpoint only, no redirects, no environment proxies, keys from `SEED_*` variables only, `User-Agent: the-seed/<version>`,
   reserved headers refused, a bounded read, and failures reported by category and HTTP status only. A new adapter
   builds on `Endpoint` (or `EndpointAdapter`); it never opens its own connection, logs a header value, or puts an
   exception's message or a URL in a report. `sdk/python/tests/test_llm_http.py` has a test per rule against a
   127.0.0.1 stub.
4. **The engine decides, the model proposes.** Anything a model chooses is an enum the engine listed; a flag the
   gate refuses is never set by a second try (the planner's: the plan is made again and the turn sets no flag; the
   writer's, or someone who may not appear: the turn is discarded); only format, prose and transport problems are retried.
   No branch on a pack's, an NPC's or a model's name: put the behaviour in data or in a shared mechanism.
5. **Unconfigured runs, auxiliaries degrade.** A capability that is not configured is off, not an error; memory,
   decisions and embeddings failing never block a turn (catch at the boundary, add a note).
6. **Untrusted input stays data.** Pack text reaches a request as a one-line JSON value (or a persona body checked line
   by line); what is printed goes through `safe_line` or `display_text`; reports go through `code_span` or
   `report_text`; error messages quote bounded values (`_show`), never a credential.

## Tests

Every test file runs on its own, on Python 3.11 and on the newest Python, and must pass on both before a commit. CI
runs on a push to `main` or to a `feat/**` branch, on a pull request, and by hand (`workflow_dispatch`). Its `tests`
job runs these on Ubuntu, macOS and Windows, each with Python 3.11 and the latest 3.x:

```bash
python -m pip install "pyyaml==6.0.4" "markdown-it-py==4.4.0" "mdurl==0.1.2"          # on Windows also "tzdata==2026.6": it has no time zones of its own
python kernel/runtime/test_seed_runtime.py
python kernel/runtime/test_boundary_probe.py
python scripts/test_seed_mcp.py
python kernel/runtime/seed_runtime.py --audit kernel/runtime/examples/mistweir --strict
for test in sdk/python/tests/test_*.py; do python "$test"; done
python server/seed-server/tests/test_server.py
python server/tests/test_run_scripts.py
python tests/golden/run_golden.py
python tests/compat/run_compat.py
```

Then it installs the SDK as a user would, into a fresh virtual environment: `sdk/python/dev-install.sh` on Ubuntu and
macOS, `sdk\python\dev-install.ps1` under Windows PowerShell on Windows. From outside the checkout it runs the installed
`seed --help`, `seed validate`, `seed audit --strict`, `seed-mcp --help`, and an MCP session with the installed
`seed-mcp --checkout <the checkout>` (`sdk/python/tests/seed_mcp_session.py`: it passes only when the templates of
that checkout are listed). On Ubuntu it also runs the install check (`sdk/python/check_install.sh python`).

The CI `specs` job installs PyYAML and markdown-it-py and runs `python scripts/generate_nexus_card.py`, `python scripts/validate_world.py`,
`python scripts/nexus_convert.py --test` and `node --check` on the four `engine/web3d/*.js` files; the `docker` job is
described in [server-and-docker.md](server-and-docker.md). Run a single test with `python <file> <Class>.<test_name>`.

- **No network.** Models are `Fake*` objects, scripted replies, or an `http.server` stub on 127.0.0.1. The MCP and
  server suites start their own processes and ports.
- **Tests are named by behaviour** (`test_a_refused_redirect_leaves_nothing_open`), not by ticket or round.
- **Platform cases skip, they do not fail:** the Windows backend's tests skip on POSIX and the shell scripts' on
  Windows; run both kinds where they apply.
- `PYTHONDONTWRITEBYTECODE=1` (as CI sets it) keeps `__pycache__` out of the tree; never commit one.

## Compatibility with main

`python tests/compat/run_compat.py` runs the entry points main has (`kernel/runtime/seed_runtime.py`,
`scripts/nexus_convert.py`) with main's arguments against main's example pack and compares what they print with what
main printed (`tests/compat/main/`, captured from the commit in `main/SOURCE` by `capture_main.py`), byte for byte:
`compat: 26 of 26 cases as main printed them`. The cases include the values of old options this tree refuses when a
command starts (a negative `--minutes-per-turn`, a `--temperature` that is not finite, an `--extra-body` that is not
a JSON object, ...), so a change of what an old option takes is caught as well, and two plays of a `--script`, with
and without the planner, against a scripted model (`scripted_model.py`: a server of the runner on 127.0.0.1 that
answers each request with the case's next reply, so no request leaves the machine and no proxy is used); a play must
ask the model for exactly the replies main asked for. The only differences allowed are the
deliberate ones of `tests/compat/EXCEPTIONS.md`, each with its reason; the runner fails when one of them no longer
changes anything. A
change of what a legacy command prints is either undone or added there with its reason, in the same commit; the
fixtures are captured again only from a new main (`git worktree add --detach DIR origin/main`, then
`python tests/compat/capture_main.py DIR`), never to make this tree pass.

## Golden turns

```bash
python tests/golden/run_golden.py
python tests/golden/run_golden.py --update
python tests/golden/run_golden.py normal_run illegal_flag
```

The first compares every scenario with its fixture and prints `golden: 10 of 10 scenarios identical` when nothing
changed (a difference prints the first 12 differing fields and exits 1). `--update` rewrites the fixtures: use it only
for an intended change of engine behaviour, commit the fixtures in the same commit, and say in the message why they
changed. The scenarios without memory (`normal_run`, `illegal_flag`, `writer_left_out`, `writer_format_retry`,
`service_unavailable`, `no_plan`, `probe_ferry_girl`, `preview`) are the engine with memory off: a change that
alters them changes what every existing pack sends, so treat that as a design change, not a refactor. The engine is
reached only through `tests/golden/adapter.py`: when code moves, only that file changes, never a fixture. The commands
it records (`seed preview`, the probe's dry run) run without any `SEED_` variable of your environment, so a shell set
up for playing (an endpoint, a model, a key) does not change a fixture.

## The install check

```bash
sdk/python/check_install.sh python3
sdk/python/check_install.sh python3.11
```

It builds two fresh virtual environments: every package installed editable one by one in dependency order, and every
package installed normally from the wheels built from the local paths, each wheel given to pip as a file (pip resolves
only PyYAML and markdown-it-py by name, never an SDK name it could take from the package index instead). In each it runs `seed --help`,
`python -m theseed.cli --help`, `seed-mcp --help`, `seed audit kernel/runtime/examples/mistweir --strict` and
`seed nexus --test`, checks where the packages were imported from and, with `sdk/python/tests/installed_from.py`, that
pip's record of where each SDK distribution came from names what the check made (the copy's package directory, or the
wheel it built), and that `seed-mcp` outside a checkout refuses to start without `--checkout`. It ends with
`install check passed`. `SEED_WHEELHOUSE=/path/to/wheels` makes it offline: wheels of setuptools, PyYAML, markdown-it-py and
mdurl in it.

It writes and removes nothing but a directory of its own: a new one (`mktemp -d`) inside the work directory given as
its second argument (it must exist; by default the temporary directory). It copies the sources there first (the
packages, and `templates/` with the kernel spec, so an editable install of the copy serves the copy as its checkout),
prunes from the copy any `build/`, `dist/` or `*.egg-info` an earlier build left next to them, and installs and builds
only from that copy. It follows no symbolic link out of that directory: a link anywhere in what it copies (a package,
its `src/` or anything below, `templates/`, the kernel spec) stops it with exit 2, naming the link, before anything
runs (remove the link, or run the check from a checkout without one); the prune walks the copy without following a
link, and the copy is looked at again before anything is built from it. On every exit, a failure or Ctrl+C included,
it removes that directory and nothing else: the checkout's own `build/` and `*.egg-info` and whatever the work
directory held stay as they were.

## Hygiene

- **No raw invisible characters** in any source, doc or commit message: zero-width characters, bidi controls,
  fillers, variation selectors, other format characters, line and paragraph separators, stray control characters.
  Write them as escapes (`"\u200b"`) or `chr(0x200B)`. `SourcePortabilityTests` in `kernel/runtime/test_seed_runtime.py`
  checks every `.py` file of the repository; `test_skill_docs.py` checks this skill. Editors and copy-paste insert
  them silently: scan before every commit.
- **Python 3.11 grammar.** Newer interpreters accept f-strings with backslashes, comments or reused quotes inside
  (PEP 701), `type` statements and generic syntax; 3.11 does not. The same test class checks every file on any
  interpreter.
- **No trademarked names** in core paths: `scripts/validate_world.py` scans `kernel/`, `nexus/`, `systems/`,
  `engine/`, `templates/`, `rfcs/`, `sdk/`, `tests/`, `server/` (this skill is under `kernel/`) and the governance
  documents.
- **Commit messages** are conventional and say what the change does: `fix(server): ...`, `feat(llm): ...`,
  `test(mcp): ...`, `docs(skill): ...`.
- **Keep this skill true.** A change to a command, an option, a message or a behaviour it describes updates it in the
  same commit; `sdk/python/tests/test_skill_docs.py` catches unknown subcommands and options, broken links, invented
  validation messages and invisible characters, but not a changed explanation.

## Platform notes

| Platform | File access (`backend_name()`) | Notes |
| :--- | :--- | :--- |
| Linux, macOS | `posix`: the root is a descriptor; every component opened with `openat`-style calls and `O_NOFOLLOW`; `fstat` before a byte is read | SIGTERM, SIGHUP end a command (exit 128 + signal) after its `finally` blocks run; Ctrl+C is 130 |
| Windows | `windows`: the root is a handle; every component opened relative to the handle before it, reparse points opened as themselves and refused; owner-only DACLs on what is created | Ctrl+Break ends a command like SIGTERM; output is UTF-8 on every code page; reserved names (`CON`, `NUL.md`, `COM1`, ...), `:` streams and trailing dots or spaces are refused |
| anything else | `fallback`: every component looked at with lstat (a link on the way refused), then opened by name (a race no path-based reader can close) | the MCP server refuses to start there |

The Windows backend's documented residuals (`sdk/python/theseed-fs/src/theseed/fs/_windows.py`): the root is resolved
by name once; a hard link to a file elsewhere reads like any file (a file with other links is never appended to or
locked); an elevated process opening the root with backup semantics skips one access check; every reparse point is
refused, so OneDrive placeholders and deduplicated files cannot be read (copy the pack to a plain directory); names
match case-insensitively and short 8.3 names reach the same entry. The POSIX residuals are of the same kind: the root
resolved once, hard links read like any file.
