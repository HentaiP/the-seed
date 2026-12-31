---
name: the-seed-kernel
description: The kernel layer of The Seed (this repository) - world packs (zones, NPC cards, quests, personas) and their validation and audits, the turn engine (seed play / seed preview), its MCP and HTTP servers, model endpoints, NPC memory and saves, and the knowledge-boundary probe. Use it whenever a task writes or validates a Seed world pack, runs seed, seed-mcp or seed-server, configures models for them, or changes code under sdk/python or server/.
---

# The Seed — kernel

This skill covers **the kernel layer only**: world packs and their validation, the turn engine, the Python SDK,
the MCP and HTTP servers, model endpoints, NPC memory and saves, and the knowledge-boundary probe. The other layers —
`systems/`, `engine/web3d/`, `nexus/` — are still being built by the community; each is meant to get its own skill
beside it when it is ready (one skill per layer, owned by that layer).

This skill describes The Seed SDK as the code at version 0.2.0 behaves (`the-seed/0.2.0`). Every command shown here
was run, every output quoted was printed by such a run (against local stand-ins where a model would be needed), and
every validation message is checked against the source by `sdk/python/tests/test_skill_docs.py`. Where this page is
short, a reference file is long: see [the index](#references).

## 1. What it is, and the eight rules it never breaks

The Seed is an open world kernel: a **world pack** (a YAML manifest plus zones, each with an environment, NPC cards,
quests and optional personas) is validated strictly, then a deterministic **engine** owns time, weather, world flags
and who may appear, while language models only plan and narrate inside JSON schemas it writes. The Python SDK
(`sdk/python/`, eleven packages in the `theseed` namespace, standard library plus PyYAML and markdown-it-py, Python 3.11+) also gives
coding agents an offline **MCP server**, ships **seed-server** (the same tools over HTTP, in Docker), keeps **NPC memory**
in **saves**, and samples whether NPCs keep their knowledge limits with a **knowledge-boundary probe**.

| # | Rule | What it means in the code | Why it matters to you |
| ---: | :--- | :--- | :--- |
| 1 | **The engine holds the state.** | Clock, phases, temperature, seeded weather, flags, who may appear and what memory records are computed by `theseed.world` and `theseed.session`. | Never write content that expects a model to set a flag, move time or change the weather; put it in `flag_rules`, `cycles` or `appears_when`. Never let a model's reply write state directly. |
| 2 | **Models only narrate and judge.** | Planner, writer, probe judge and decisions return proposals in a schema; the gatekeeper checks them. | A persona or prompt line cannot grant a power. To make something possible, add a rule the engine checks. |
| 3 | **The engine lists the candidates.** | Speakers, `on_stage`, `set_flags` and decision answers are enums of what is legal now; an answer off the list is refused. | A flag that cannot be set now is not even offered. New code that lets a model choose lists the options first. |
| 4 | **A refused flag gets no second chance.** | The planner's refused flag costs the turn its flag, not the turn: the plan is made again, told only that none can be established, and whatever it proposes then sets nothing. A flag the writer proposes discards the whole turn at once. Someone on stage who may not appear, like a format, prose or transport problem, is retried and discards the turn at the last attempt (two attempts per model call). | A flag that "never sets" is a rule problem (phase, prerequisite, `npc_present`), not bad luck. Never add retries around a gate refusal. |
| 5 | **Unconfigured still runs.** | Each of the five capabilities has a stand-in; `validate`, `audit`, `preview`, `probe --dry-run` and the MCP server need no model; memory off sends exactly the old requests. | A missing model turns a feature off, never crashes. New capabilities need an Unconfigured stand-in and a Fake. |
| 6 | **Validate first; reject the whole zone, listing every error.** | One error and nothing runs; all errors are listed (bounded); nothing is guessed or half-accepted. | Fix every listed error, then validate again. Do not look for a way to "run it anyway". |
| 7 | **No special cases.** | No branch on a pack's, NPC's or model's name; model names are opaque strings. | Behaviour lives in data or in a shared mechanism. `if npc_id == ...` is always the wrong fix. |
| 8 | **Auxiliary systems degrade, never block.** | Memory, decision and embedding failures leave the turn running without them, with a note such as `（記憶：本回合不帶記憶（…））`. | Catch an auxiliary system's failures at its boundary; a turn must not fail because of it. |

## 2. I want to ...

| I want to ... | Do this | Read |
| :--- | :--- | :--- |
| start a zone | `python kernel/skills/the-seed-kernel/scripts/new_zone.py --pack mypack --zone-id zone-001 --name 霧港`, or the MCP tool `scaffold_zone` | [world-pack-format.md](references/world-pack-format.md) |
| know what a field may hold | look it up | [world-pack-format.md](references/world-pack-format.md) |
| check one zone | `seed validate mypack/zones/zone-001 --pack-root mypack` | [validation-errors.md](references/validation-errors.md) |
| check a whole pack (CI) | `seed audit mypack --strict` | [validation-errors.md](references/validation-errors.md) |
| understand an error message | find it | [validation-errors.md](references/validation-errors.md) |
| have the world do things by itself, or stop an event | write the optional files and fields; `seed-server play admin --data DATA event-stop` | [living-world.md](references/living-world.md) |
| let a player fight something | write `<zone>/foes.json` (optional) | [fights.md](references/fights.md) |
| see the requests a turn sends (a preview: no model is called) | `seed preview mypack/zones/zone-001 --pack-root mypack` | [engine-turns.md](references/engine-turns.md) |
| play | `seed play ... --base-url URL --model NAME` | [engine-turns.md](references/engine-turns.md), [models.md](references/models.md) |
| know why a turn was discarded | read its notes | [engine-turns.md](references/engine-turns.md) |
| write a persona, or test NPC knowledge limits | `seed probe ... --dry-run`, then a real run | [personas-and-probe.md](references/personas-and-probe.md) |
| save, resume, give NPCs memory | `--save DIR`, `--memory DIR` | [memory-and-saves.md](references/memory-and-saves.md) |
| configure decision, embedding, headers, User-Agent | `--models FILE` and the capability options | [models.md](references/models.md) |
| let an agent validate packs over MCP | `seed-mcp --root mypack` | [mcp.md](references/mcp.md) |
| run the server, with or without Docker | `seed-server ...`, `server/run_linux.sh ...` | [server-and-docker.md](references/server-and-docker.md) |
| use the packages from Python | import them | [sdk-api.md](references/sdk-api.md) |
| change SDK code | follow its rules and run its tests | [contributing.md](references/contributing.md) |

## 3. Install

Python 3.11 or newer; the only third-party packages are PyYAML and markdown-it-py (4.3 or newer; with mdurl, which it needs). Docker is needed for the server image only.

```bash
python3 -m venv .venv && . .venv/bin/activate
sdk/python/dev-install.sh                      # every SDK package, editable: gives seed and seed-mcp
python -m pip install -e server/seed-server    # the server as well (after the SDK)
sdk/python/check_install.sh python3            # the install check, in fresh environments of its own
```

- `sdk/python/dev-install.sh` (Windows: `powershell -File sdk\python\dev-install.ps1`) installs all eleven packages
  editable in dependency order, from a checkout; `PYTHON=/path/to/python` picks the interpreter, extra arguments go to
  pip. `python -m theseed.cli` is `seed` too.
- Single packages install the same way, listing the ones they depend on. This is a validator without the engine (and
  without a `seed` command):

  ```bash
  python -m pip install -e sdk/python/theseed-core -e sdk/python/theseed-fs -e sdk/python/theseed-pack
  ```
- The meta package `the-seed` depends on every package at `==0.2.0`. A regular (non-editable) install builds wheels
  from the local paths first and gives pip those files, as `sdk/python/check_install.sh` does (asked for `the-seed` by
  name, pip may take a distribution of that name from the package index instead); such an install, outside a
  checkout, has no templates to serve, so start `seed-mcp` with `--checkout /path/to/the-seed`.
- Without installing anything: `python kernel/runtime/seed_runtime.py`, `python kernel/runtime/boundary_probe.py`,
  `python scripts/seed_mcp.py` and `python scripts/nexus_convert.py` put the SDK on the path themselves.

## 4. The ten-minute path

**1. Scaffold a zone.** The helper asks the MCP tool `scaffold_zone` for the files (its rules, not new ones), writes
them, and validates the result. It never overwrites; an existing pack keeps its `world-pack.yaml`. It writes through
`theseed.fs.SaveRoot` opened on the pack: the zone directory is made exclusively, each file is created exclusively,
and nothing goes through a link (on Windows through any junction or other reparse point), so it never writes outside
the pack. What it makes is yours alone (0700 and 0600; on Windows an owner-only access list).

```bash
python kernel/skills/the-seed-kernel/scripts/new_zone.py --pack mypack --zone-id zone-001 --name 霧港
```

```text
wrote world-pack.yaml
wrote zones/zone-001/: README.md, environment.yaml, npcs/npc-zone-001-keeper.md, quests/q-zone-001-intro.md
✓ 霧港（zones/zone-001）: matches the Seed formats
NPC npc-zone-001-keeper; quest q-zone-001-intro; flag zone_001_intro_done
next: replace the template text with your own, then run seed validate and seed audit --strict
```

On a refused input it writes nothing and exits 2 (`new_zone: zone_id must match [a-z0-9][a-z0-9-]{0,31}`), and so
it does when the zone directory exists already or a link, a junction or a file is in the way.

**2. Write the content.** Replace the template text: the NPC card's `knows`, `does_not_know`, `daily_routine` (keys
are the zone's phase ids: `morning`, `afternoon`, `evening`, `night` unless you define `cycles`), the quest's flags
and their `flag_rules`, the environment's senses; optionally a persona in `personas/` from `templates/persona.md`.
Every field: [world-pack-format.md](references/world-pack-format.md). The example pack
`kernel/runtime/examples/mistweir` uses every optional feature.

**3. Validate.**

```bash
seed validate mypack/zones/zone-001 --pack-root mypack
```

```text
✓ 霧港（zones/zone-001）: matches the Seed formats
```

Success exits 0. Otherwise it prints `zone does not match the Seed formats:` and every error (exit 2); a zone path
that is wrong or outside `--pack-root` exits 1. Fix every error and run it again.

**4. Audit the pack.**

```bash
seed audit mypack --strict
```

```text
# World-pack validation

Every zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.

## ✓ zones/zone-001
```

With `--strict` it exits 1 when any zone fails or none is found; 2 when it could not run. Put this in CI.

**5. Preview the requests.** No model is called; it prints the planner's and the writer's messages and schemas.
Check that the roster, flags and opening line are what you meant.

```bash
seed preview mypack/zones/zone-001 --pack-root mypack
seed preview mypack/zones/zone-001 --pack-root mypack --no-plan
```

**6. Play** against any OpenAI-compatible endpoint that supports `response_format: json_schema`. The key, if the
endpoint needs one, is read from `SEED_LLM_API_KEY` only.

```bash
seed play mypack/zones/zone-001 --pack-root mypack --base-url http://127.0.0.1:8000/v1 --model your-model
```

```text
⚡ 霧港 — 霧港
指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 5 分鐘。


> 我剛抵達這裡，先看看四周。
```

(followed by the turn's narration, the NPCs' lines and `你可以：…` choices; a full session, with a flag set and a
refused one, is in [engine-turns.md](references/engine-turns.md)). Add `--save saves/one` or `--memory saves/one` to
keep the game ([memory-and-saves.md](references/memory-and-saves.md)).

**7. Probe the NPCs' knowledge limits.** `--dry-run` lists the probes and the first request without a network call;
a real run needs a model and writes a report.

```bash
seed probe mypack/zones/zone-001 --pack-root mypack --dry-run
seed probe mypack/zones/zone-001 --pack-root mypack --base-url http://127.0.0.1:8000/v1 --model your-model --out probe-report.md --json probe-report.json --strict
```

Against a stand-in whose scripted NPC dodged every question, the second run ended
`7 條試探（PASS 3｜FAIL 3｜UNCLEAR 1｜ERROR 0）` and exited 1 (`--strict` and a FAIL). Read the report, change the card
or persona, run again: [personas-and-probe.md](references/personas-and-probe.md).

## 5. Rules for writing world content

- **Original only.** No trademarked or copyrighted names, characters, places, lines or recognisable designs from
  commercial works, anywhere in a pack or in this repository. Fan worlds live in their own repositories.
  `source: derived` in a persona means derived from another original document of the same pack.
- **Ids are names** (`[A-Za-z][A-Za-z0-9_\-]{0,63}`), written exactly: `npc_id`, flag names, phase and cycle ids, a
  persona's `npc_id`. `npc_id`, `name` and aliases share one namespace per zone. The MCP scaffold's `zone_id` is
  stricter: `[a-z0-9][a-z0-9-]{0,31}`.
- **The NPC card is the authority.** A persona may describe how a person thinks, speaks and reacts, with example
  lines; it may not widen `knows`, reveal `does_not_know`, make the NPC appear before `appears_when`, cross
  `boundaries` or set a flag. It may not contain code fences, lines starting with `=====` or with an engine section
  marker, and its body must stay within 24 KiB.
- **Knowledge limits are soft.** The engine never reads a line of dialogue: the model keeps `knows` and
  `does_not_know` because the prompt says so, and `seed probe` samples whether it does. Write concrete `knows` items
  (the probe asks about each one and fails an NPC that refuses) and `does_not_know` items the NPC can plausibly lack.
- **Flags are rules.** Declare each flag in a quest (`world_flag.<name> = true` or a `flag_rules` key); express "when"
  with `phases`, "after what" with `requires_flags`, "after any of these" with `requires_any_flags`, "not both" with `excludes_flags`, "only with this person" with
  `npc_present`. The `trigger` text is what the planner reads to decide whether the action earned the flag. A flag
  that other zones read is listed in `world-pack.yaml`'s `shared_flags` with its owner zone: only the owner zone may
  set it, and another zone reads it as `<zone_id>/<flag>` in `requires_flags`/`requires_any_flags`/`excludes_flags`.
- **No hidden characters.** Files under `npcs/` and `personas/` refuse invisible format characters (zero-width, bidi
  controls, ...; U+200C and U+200D excepted), raw or as YAML escapes; every YAML file refuses unpaired surrogates,
  anchors, aliases and duplicate keys.
- **A pack from someone else is prompt input.** Read its raw files (raw HTML and link definitions reach the writer)
  before you play it.

## 6. Rules for changing code

- **Keep the dependency graph one-way** (`core ◄ fs ◄ pack ◄ world ◄ session ◄ probe`; `llm` uses `core` alone;
  `memory` uses `core` and `fs`; `nexus` uses `core`, `fs`, `pack`; `mcp` uses `core`, `pack`, `nexus`; `cli` everything). `core` does no IO;
  `theseed.fs` is the only place that opens files; signals live in `theseed.cli.signals` and `theseed.mcp.stdio`.
  `sdk/python/tests/test_import_direction.py` enforces it.
- **One HTTP client.** Model traffic goes through `theseed.llm.client.Endpoint` only: configured endpoint, no
  redirects, no environment proxies, keys from `SEED_*` variables, `User-Agent: the-seed/<version>`, reserved headers
  refused, failures reported as category and status. Never log a header value, a key or a URL with credentials.
- **Standard library, PyYAML and markdown-it-py only** for the SDK (the one optional extra is `theseed-nexus[sign]`, `cryptography`,
  for Seed Nexus signatures; without it signing fails closed); the server adds nothing either. One version for every package.
- **Golden turns:** `python tests/golden/run_golden.py` must report `10 of 10 scenarios identical`. Update fixtures
  (`--update`) only for an intended change of behaviour, in the same commit, saying why; the memory-off scenarios are
  what every existing pack sends.
- **Tests on both interpreters** (3.11 and the newest), each file on its own, no network (`Fake*` models or a
  127.0.0.1 stub), named by behaviour; keep the 3.11 grammar (no PEP 701 f-strings, `type` statements or generic
  syntax). The exact list is in [contributing.md](references/contributing.md).
- **No raw invisible characters** in sources, docs or commit messages: escape them (`"\u200b"`).
- **Keep this skill true:** when a command, option, message or behaviour changes, update the page that quotes it.

## 7. Troubleshooting

| You see | Cause | Do |
| :--- | :--- | :--- |
| `zone does not match the Seed formats; nothing will run:` and a list | the zone fails validation (`seed play`, `seed preview` exit 2) | fix every listed error: [validation-errors.md](references/validation-errors.md) |
| `zone directory not found: /path/to/...` or `zone ... is outside the trusted pack root ... (use --pack-root)` | a wrong zone path, or `--pack-root` missing (default: the working directory) | pass the zone path and `--pack-root` of the pack |
| `seed play` stops at once with `--base-url and --model are required to play` (exit 2) | no model configured; `seed play` has no `--dry-run` | give `--base-url` and `--model` (or `SEED_LLM_BASE_URL`, `SEED_LLM_MODEL`); to inspect requests use `seed preview` |
| `（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）` with `（模型服務錯誤：HTTPError, HTTP 401）` or `HTTP 403` | the endpoint refused the request: missing or wrong key, or a header it requires | `export SEED_LLM_API_KEY=...` (or `api_key_env` in a models file); some endpoints require extra headers: `--header 'X-Example-Session={session}'` |
| the same with `HTTP 302` | redirects are refused, by design | use the final URL as `--base-url` |
| the same with `HTTP 400` | the endpoint rejected the request, typically `response_format` of type `json_schema`; there is no fallback to another format | use an endpoint, or a server setting, with structured JSON-schema output |
| the same with `URLError (ConnectionRefusedError)` or `TimeoutError` | nothing is listening, or it is too slow | start the endpoint; check the port and path (`/v1` gets `/chat/completions` appended) |
| `seed play: error: base URL may not carry user:password@ credentials or a #fragment (the value is not echoed)` | credentials in the URL | put the key in `SEED_LLM_API_KEY` |
| `seed play: error: --base-url sends the text requests to a host the models file does not give them; ...` (or `SEED_LLM_BASE_URL sends ...`) | with a models file, a capability's requests would go to a host the file does not give it, where neither the file's key nor its headers may go | `--api-key-env SEED_<NAME>` naming the key for that host, or give the host in the models file ([models.md](references/models.md)) |
| `（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）` with `⛔ 守門拒絕規劃（安排了不得登場的人物），本回合作廢` | the gatekeeper refused the cast | someone may not appear yet (`appears_when`), or is no NPC of the zone; try another action, or fix the card |
| a turn that goes on with `（規劃提出的旗標不能成立（<flag>（條件不符）），本回合不成立任何旗標）` | the planner proposed a flag the rules refuse; the turn is played without any | a rule says no: phase, prerequisite, exclusion, `npc_present`; try another action, or fix the rule |
| `<file>: cannot be read (symlinks are refused)` on Windows for a file that is no link | every reparse point is refused: OneDrive placeholders, deduplicated files | keep packs and saves outside folders OneDrive manages (for example `C:\path\to\packs`) |
| lines `System.Management.Automation.RemoteException` among docker's output (older `run_windows.ps1`) | Windows PowerShell 5.1 turned blank stderr lines into error records | current `run_windows.ps1` prints their text and drops blank lines; update the checkout |
| `run_linux.sh: these mount sources are missing; nothing was started:` | a Docker mount directory does not exist | create the three directories first |
| `... can be entered or read by its group or by others (drwxr-xr-x), and the token is kept there; nothing was started.` | the data directory is open to others | run the printed `chmod 700 '...'`, or add `--protect-data` (Windows: the printed `icacls`, or `-ProtectData`) |
| looking for the server's token | it is `DATA/secrets/token` (0600 in a 0700 directory); logs show only its fingerprint | read it there; send `Authorization: Bearer <token>`; delete the file and restart to rotate |
| `secrets/token below the data directory holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and -, with nothing around it, not even a line end): remove that token file and a new one is made on the next start; the rest of the secrets directory stays` | the token file was edited or truncated | delete it and restart |
| `the world pack changed since this save was written:` and a file list (exit 2) | the pack was edited after the save | `--accept-pack-change` to resume anyway, or start a new save |
| `seed probe: error: --base-url and --model are required unless --dry-run is used` | a real probe run without a model | add them, or use `--dry-run` |
| `seed_mcp: --root 'no-such-pack' cannot be used: not found` | the MCP server's root does not exist | start it from the right directory, or give an absolute `--root` |
| `this SQLite has no FTS5: NPC memory is searched with LIKE (slower, same ranking)` | the Python build's SQLite lacks FTS5 | nothing to fix: recall works and ranks the same |

## References

| File | Covers |
| :--- | :--- |
| [references/world-pack-format.md](references/world-pack-format.md) | every file of a pack, every field (type, required, limits), with the template it comes from; cycles, flag rules, budgets |
| [references/validation-errors.md](references/validation-errors.md) | every validation message, grouped, with its meaning and fix (checked against the source) |
| [references/trades.md](references/trades.md) | money and things: `items.yaml`, `trades.yaml`, what a turn is told of them and what the audit says |
| [references/living-world.md](references/living-world.md) | what a world does by itself, by its clock, its weather and its flags: who is where when (`routine.json`), an NPC card of several times (`periods`), bells that ring the time (`chimes`), the weather of a day (`weather_days`), events with stages, counts and an end that always comes (`events/*.yaml`), what is still to be seen after a quest (`afterwards`) |
| [references/fights.md](references/fights.md) | whom a player may fight in a zone (`foes.json`): the numbers, the moves and what is seen before each, and what a round does |
| [references/engine-turns.md](references/engine-turns.md) | planner, gatekeeper, writer, commit; what voids a turn and what retries; flags, `appears_when`, `npc_present`, cycles; `--no-plan`; `seed preview`; in-game commands; golden turns |
| [references/personas-and-probe.md](references/personas-and-probe.md) | the persona layer (frontmatter, sections, anchor table) and the boundary probe (kinds, prechecks, judge, evidence rule, verdicts, reports) |
| [references/models.md](references/models.md) | the five capabilities, Unconfigured and Fake, the OpenAI-compatible text endpoint, keys, network rules, User-Agent, headers and `{session}`, the models file, decisions (typed questions), embeddings (base or whole URL), speech and transcription |
| [references/memory-and-saves.md](references/memory-and-saves.md) | tiers, origins, what is recorded, recall lanes, consolidation, the save directory, `index.json` and the zone files, the pack lock, `--save`, `--memory`, `--accept-pack-change`, preview with memory |
| [references/mcp.md](references/mcp.md) | `seed-mcp`: the protocol, the eight tools with their input schemas, requests and responses from a real session, limits, `--root`, `--checkout` |
| [references/server-and-docker.md](references/server-and-docker.md) | `seed-server` routes, token, limits, health, `check_server.py`; the image, compose mounts, the three run scripts (start, stop, data protection), PowerShell 5.1 |
| [references/sdk-api.md](references/sdk-api.md) | the package map and dependency rules; Python examples (`PackRoot`, `load_zone`, `validate_zone`, `audit`, `World`, `Session.act`, `Session.preview`, `ModelSet`, memory stores, saves) with their real output |
| [references/contributing.md](references/contributing.md) | repository layout, the tests and CI matrix, golden turns, the install check, hygiene, platform notes |
| [scripts/new_zone.py](scripts/new_zone.py) | scaffold, write and validate a zone (the MCP `scaffold_zone` tool, on disk) |
