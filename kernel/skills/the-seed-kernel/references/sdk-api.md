# The SDK as a library

Source: `sdk/python/*/src/theseed/`. Every example below is a script that was run from the repository root with the
SDK installed (`sdk/python/dev-install.sh`); the output under it is what it printed. The longer, Chinese-language
overview is [`sdk/python/README.md`](../../../../sdk/python/README.md).

## The packages

Eleven distributions share the `theseed` namespace (PEP 420: there is no `src/theseed/__init__.py`), all at version
`0.2.0`, Python 3.11+, standard library plus PyYAML and markdown-it-py only. The meta package `the-seed` pins every other one with `==`.

| Distribution | Module | Holds |
| :--- | :--- | :--- |
| `theseed-core` | `theseed.core` | the data types of a validated zone (`Phase`, `Npc`, `Quest`, `Persona`, `Zone`, `ValidationResult`), errors (`PackError`, `BudgetSpent`, ...), `ValidationLimits`, text safety (`visible_form`, `display_text`, `report_text`, `safe_line`, `dump_json`), `NAME_RE`, the engine's section markers; no IO at all |
| `theseed-fs` | `theseed.fs` | the only code that opens files: `PackRoot`, `SaveRoot`, `Scratch`, `write_report`, `read_named`, `backend_name()` |
| `theseed-pack` | `theseed.pack` | world packs: the restricted YAML loader, every format, cross-file analysis, `load_zone`, `validate_zone`, `audit` |
| `theseed-world` | `theseed.world` | world state: clock and cycles, temperature, seeded weather, flag rules, who may appear, routines, places, `snapshot()` / `restore()` |
| `theseed-llm` | `theseed.llm` | the five model capabilities, their stand-ins and fakes, the one HTTP client, `ModelSet` |
| `theseed-memory` | `theseed.memory` | NPC memory: events, tiers, ranking, consolidation, `InMemoryStore`, `SqliteStore` |
| `theseed-session` | `theseed.session` | the turn engine (`Session`, `TurnResult`) and the save format (`theseed.session.save`) |
| `theseed-probe` | `theseed.probe` | the knowledge-boundary probe |
| `theseed-nexus` | `theseed.nexus` | Seed Nexus avatar conversion and its input rules |
| `theseed-mcp` | `theseed.mcp` | the MCP tools (`tools`) and the stdio transport (`stdio`) |
| `the-seed` | `theseed.cli` | the meta package and the commands `seed` and `seed-mcp` (`python -m theseed.cli` is `seed`) |

The server (`server/seed-server`, module `theseed_server`) is outside the SDK and depends on `core`, `fs`, `pack` and
`mcp`.

## Dependency rules

```text
core ◄── fs ◄── pack ◄── world ◄── session ◄── probe
  ▲                 ▲                 ▲  ▲
  ├── llm ──────────┼─────────────────┘  │
  ├── memory ──(fs)─┼────────────────────┘
  ├── nexus ──(pack)┤
  └── mcp ──────────┴── (pack, nexus)
cli (the-seed) → every package
```

A package may import what it depends on, directly or through its dependencies, and nothing else; `llm` uses `core`
alone, `memory` uses `core` and `fs`. `sdk/python/tests/test_import_direction.py` reads every module's imports (without
importing them; a relative import is resolved against its module as Python resolves it, so `from ..session import x`
in `core` is caught) and also checks: `core` does no IO; only `theseed.fs` opens, reads or writes a file (nowhere else
the builtin `open()`, a path's `open(mode)`, `read_text()`, `read_bytes()`, `write_text()` or `write_bytes()`; a
file named on the command line is read with `theseed.fs.read_named(path, *, limit)`: bounded, a regular file only,
never waiting on a FIFO); descriptor-relative file access and the operating system's own interfaces (`ctypes`,
`msvcrt`, `_winapi`, `winreg`, `fcntl`) appear in `theseed.fs` only; signals are named only by
`theseed.cli.signals` and `theseed.mcp.stdio`; each `pyproject.toml` declares the siblings it imports; no SDK module
imports the server.

## Validate and audit: `theseed.fs`, `theseed.pack`

```python
from theseed.fs import PackRoot, backend_name
from theseed.core import PackError
from theseed.pack import audit, load_zone, validate_zone

print(backend_name())
with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    zone = load_zone(root, "zones/zone-001")             # PackError when the zone does not validate
    print(zone.name, [n.id for n in zone.npcs], [p.tier for p in zone.personas])
    print([q.flags for q in zone.quests])
    result = validate_zone(root, "zones/zone-001")       # never raises
    print(result.ok, result.error_total)
    report = audit(root, strict=True)
    print(report.code, report.zones, report.failed, report.errors)

with PackRoot.open("broken-pack") as root:
    result = validate_zone(root, "zones/zone-001")
    print(result.ok, result.error_total)
    for error in result.errors:
        print(" -", error)
    try:
        load_zone(root, "zones/zone-001")
    except PackError as e:
        print(type(e).__name__, e.total, "|", e)
```

```text
posix
霧堰村與燈守塔 ['npc-mw-ferry-girl', 'npc-mw-lamp-warden'] ['VENDOR']
[['mw_shallows_relit', 'mw_beast_driven_off', 'mw_beast_slain']]
True 0
0 1 0 0
False 10
 - world-pack.yaml: unknown key 'theme'
 - world-pack.yaml: ruleset.magic_system is required (none / elemental / tactical_tech / custom)
 - README.md: unknown key 'mood'
 - environment.yaml.atmosphere.temperature_c: invalid value 'warm'
 - environment.yaml: hearing.layers is required
 - npcs/npc-a.md.npc_id: invalid value 'npc a'
 - npcs/npc-a.md: unknown key 'mood'
 - npcs/npc-a.md: persona.knowledge_scope must have non-empty knows and does_not_know lists
 - quests/q-a.md.type: invalid value 'side_quest'
 - README.md: zone_id 'zone-01' does not match environment.yaml 'zone-001'
PackError 10 | world-pack.yaml: unknown key 'theme' (and 9 more errors)
```

(`broken-pack` is the deliberately broken pack of [validation-errors.md](validation-errors.md).)

- `PackRoot.open(path)` resolves the root once and keeps a descriptor (posix) or a handle (windows); every read,
  listing and look below it walks down from there without following links (`is_dir(rel)` is false for a link, whatever
  it points to: a link is never resolved). Use it as a context manager; once closed, every operation raises
  `ValueError`. Also: `read_bytes(rel, *, limit)`, `listdir(rel=".")`, `exists(rel)`, `kind(rel)`, `is_dir(rel)`,
  `sub(rel)`, `record_reads()` (keeps the SHA-256 of every file read: a save's pack lock).
- `backend_name()` is `posix`, `windows` or `fallback` (a platform with neither: every component is looked at with
  lstat, a link on the way refused (on Windows any reparse point, a junction included), then the entry is opened by
  name, with the race that implies). A listing without a descriptor (`scan_beneath`, `listdir` on the fallback) needs
  a valid identity of the directory it lists, before and after; a root that is gone, is a link or cannot be looked at
  raises OSError instead — never a listing of the working directory.
- `load_zone(root, zone_rel, *, limits=ValidationLimits(), session=None)` returns a `Zone` or raises `PackError`
  (`errors`: the kept messages, `total`: all that were found). `validate_zone` is the same without raising
  (`ValidationResult`: `ok`, `errors`, `error_total`, `stopped`, `warnings`, `zone`). `Zone.warnings` holds what does
  not stop the zone from running: the prerequisite analysis passed its work budget, so not every flag or NPC that can
  never unlock may have been found (`Zone.unfinished` holds these: no pass for a strict audit, nor for a pack that is
  loaded whole); `valid` never looks at it. `root` may be a `PackRoot` or a path.
  `limits=None` turns every budget off: only do that for trusted input. A zone is valid when no error was found at
  all (`Zone.valid`, `error_total == 0`), never when `errors` merely holds no message: a bounded validation keeps at
  most `max_zone_errors` messages and counts every error. `ok`, `load_zone`, `World`, the command line, the probe, the
  MCP tools and the server's health all ask that one question.
- `audit(root, rel=".", *, strict=False, limits=ValidationLimits(), max_zones=None, serving=False)` returns an `AuditReport`
  (`text`, `code`, `zones`, `failed`, `errors`, `truncated`, `stopped`, `warnings`). `code` is 0, 1 (with `strict`: a
  failure, or no zone) or 2 (could not run); warnings never change it. The checks across zones are
  `theseed.pack.analysis.cross_zone_validate(zones, limits=None, warnings=None, public=None, early=None)`, which `zones_of_pack` makes
  too: its errors are listed under `## ✗ shared flags`, what it appends to `warnings` under `## ⚠ prerequisites across
  zones`, and what it appends to `public` (about names marked `publicly_known`; without it, to `warnings`) under
  `## ⚠ names of NPCs`. A name that gives away an NPC who is not there yet is an error, unless `early` is given: then it
  is appended there. `audit(serving=True)` (the server's health) and `zones_of_pack` take it as a warning.
  `zones_of_pack(pack_root, warnings=None)` and `pack_of_zone(zone, warnings=None)` append the same, after each zone's own.
- `theseed.pack.load_zone_at(path, boundary, limits=...)` is what the command line calls with a zone path; a zone
  outside the boundary raises `SystemExit` with the message.

## Play a turn: `theseed.world`, `theseed.session`

```python
from theseed.fs import PackRoot
from theseed.llm import FakeText
from theseed.pack import load_zone
from theseed.session import Session
from theseed.world import World

with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    zone = load_zone(root, "zones/zone-001")

script = [
    {"name": "turn_plan", "reply": {"player_intent": "點亮淺灘的燈", "beat": "玩家把熄掉的燈籠重新點亮",
                                    "progress": "推進劇情", "on_stage": [], "set_flags": ["mw_shallows_relit"]}},
    {"name": "turn", "reply": {"narration": "你把燈油倒進燈籠，火光沿著河岸亮起來。", "present": [], "dialogue": [],
                               "choices": ["找擺渡人", "回燈守塔"]}},
    {"name": "turn_plan", "reply": {"player_intent": "殺水獸", "beat": "玩家衝向淺灘", "progress": "推進劇情",
                                    "on_stage": [], "set_flags": ["mw_beast_slain"]}},
    {"name": "turn_plan", "reply": {"player_intent": "殺水獸", "beat": "玩家在淺灘找不到水獸", "progress": "日常互動",
                                    "on_stage": [], "set_flags": []}},
    {"name": "turn", "reply": {"narration": "淺灘上只有霧，水面靜得像一面鏡子。", "present": [], "dialogue": [],
                               "choices": ["回燈守塔", "等到入夜"]}},
]
world = World(zone, seed=0, start_minute=25)
model = FakeText(script)
session = Session(world, model)
result = session.act("我帶著燈油走到蘆葦淺灘，把熄掉的燈籠重新點亮。")
print(result.status, result.flags_set, result.cause, result.notes)
print(result.world_snapshot)
flagless = session.act("我白天就去淺灘把水獸砍了。")
print(flagless.status, flagless.flags_set, flagless.retries)
print(flagless.render())
print(model.remaining(), [call["name"] for call in model.calls])

preview = Session(World(zone), None).preview("我看看四周。")
print(sorted(preview), preview["note"])
print([m["role"] for m in preview["planner"]["messages"]], [m["role"] for m in preview["writer"]["messages"]])
```

```text
committed ('mw_shallows_relit',) None ('✅ 旗標成立：mw_shallows_relit',)
{'version': 1, 'world_id': 'mistweir-example', 'zone_id': 'zone-001', 'seed': 0, 'minute': 30, 'flags': ['mw_shallows_relit'], 'last_reply': '你把燈油倒進燈籠，火光沿著河岸亮起來。\n\n你可以：找擺渡人／回燈守塔'}
committed () ('plan_flag',)
淺灘上只有霧，水面靜得像一面鏡子。

你可以：回燈守塔／等到入夜

（規劃提出的旗標不能成立（mw_beast_slain（條件不符）），本回合不成立任何旗標）
0 ['turn_plan', 'turn', 'turn_plan', 'turn_plan', 'turn']
['note', 'planner', 'writer'] （預覽：人格檔案區塊對所有有人格檔案的 NPC 都印出；實際遊玩時只附本回合登場的 NPC。）
['system', 'user'] ['system', 'user']
```

The refused flag cost the second turn its flag, not the turn: the plan was asked for again (`retries`), and the writer told of
what happened without it.

- What a world does by itself, and the host's part in it (`set_weather`, `start_event`, `stop_event` of `World`, `Session` and `SharedWorld`): [living-world.md](living-world.md).
- `World(zone, seed=0, start_minute=0, weather_pace=WeatherPace())` (a zone with errors raises `ValueError`). Also: `advance(minutes)`, `phase()`,
  `phases_ahead()`,
  `active_phases()`, `temperature()`, `weather()`, `settable_flags()`, `check_flags(proposals, cast)`,
  `clock_text()`, `snapshot()`, `restore(snapshot)`.
- `Session(world, models, *, memory=None, plan=True, attempts=2, history_turns=6, minutes_per_turn=5,
  memory_pace=MemoryPace())`. `models` is
  a `TextGeneration`, or an object holding one as `.text` (a `ModelSet`, whose `decision` and `embedding` then serve
  memory recall). `None` or an unconfigured model can preview but not play: `act` then raises
  `RuntimeError("--base-url and --model are required to play; use --dry-run to inspect prompts")`.
- `act(player_input, *, advance=True)` returns a `TurnResult`: `status` (`committed` or `discarded`), `text`,
  `flags_set`, `notes`, `world_snapshot`, `cause` (`refused`, `service`, `closed` for a turn whose shared world was closed meanwhile, or None), `reason` (a finer code for the
  host's records, such as `format`, `magic` or `bad_output_empty`; None when committed), `committed`, `render()`.
  `passages` says where each piece of `text` stands, by characters: the narration, then each spoken line with its
  speaker's display name (`kind`, `start`, `end`, `name`); they fill the first `body_chars` characters, and the offered
  actions follow. `speakers` are the ids of the NPCs who spoke.
- `preview(player_input)` returns `{"planner": {"messages", "schema"} | None, "writer": {"messages", "schema"},
  "note"}` and sends nothing. `advance(minutes)` moves the clock outside a turn; `resume(snapshot, turn,
  consolidated_day=None, shared_flags=None, *, memory_turn=None, elapsed_minutes=None)` sets a saved state, drops what the session held of
  the turns it played (histories, last plan and outcome, recall), owes the end of every day after `consolidated_day`
  (consolidated at the start of the next `act` or `advance`; None, or a day past the world's, counts the world's day as
  handled) and brings its memory back to the commit point (`rewind_memory`: what the store holds of a later turn is
  discarded, the world save being the commit point); both return the notes of the memory (how many memories went, or
  what could not be done). `shared_flags` is the save's shared flag list (`<owner>/<flag>`), which replaces the world's
  shared flags. `memory_turn` is the memory's commit point when it is not `turn` (an integer of at least `turn`; None:
  `turn`): a multi-zone save counts the turns of all its zones, so the memory is brought back to that sum and the
  session's turns are recorded after it (`memory_turn_base`, so a memory event's turn is `memory_turn_base + turn`).
  `elapsed_minutes` is the save's played-minutes clock (RFC-0002 §2.6; None: the snapshot's minute): a memory shared
  across zones (COMPANION, WORLD_UNIQUE) is recorded, recalled and consolidated by it, a VENDOR's by its zone's
  `minute`; `Session.act` and `advance` add the minutes the clock moves on. `Session.turn` stays this zone's own turn
  count. A snapshot that does not fit raises `ValueError` and changes nothing, the shared flags included.
  `consolidated_day` (a property) is the last day whose end was handled: what a save keeps.
  `session_id` is the id `{session}` headers send. `World(zone, seed=0, start_minute=0)` refuses a start minute that is
  not a whole number of at least 0 (`ValueError`).
- `World.join_pack(zones)` (`zones`: every zone of the pack by zone id, as `theseed.world.zones_of_pack` gives them)
  makes the world know the world-layer exclusive pairs of the whole pack (`World.pack_pairs`,
  `theseed.world.world_layer_pairs`): a world flag here, or the shared flag this zone owns, is then refused when a
  pair another zone declares excludes it and its other end holds (a shared flag in the shared list, another zone's
  world flag in `World.zone_flags`, which `SaveGame.resume` fills from the save). `seed play` and `seed preview` do
  it for a pack that declares `shared_flags` (`theseed.world.pack_of_zone(zone)` loads the zones, or raises
  `PackZonesError`: such a pack is played whole or not at all, RFC-0002 §2.4); a host that builds its own World
  need not: `SaveGame.start` and `SaveGame.resume` join the pack when the World has not, and refuse with a `SaveError`
  when it cannot be loaded whole. (A host that plays without a save joins it itself.) `SaveGame.write` refuses a save
  that would hold both flags of a pair, which no zone would resume, so a session is begun or resumed before it plays. A
  pack without `shared_flags` has no pair across zones: there is nothing to join. `ValueError` when the world's zone is
  not among `zones`, or one is of another world.

## Memory and saves: `theseed.memory`, `theseed.session.save`

```python
import tempfile

from theseed.fs import PackRoot, SaveRoot
from theseed.llm import FakeText, ModelSet
from theseed.memory import InMemoryStore, MemoryEvent, RecallQuery, SqliteStore, TierPolicy
from theseed.pack import load_zone
from theseed.session import Session
from theseed.session.save import SaveGame, pack_lock
from theseed.world import World

with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    reads = root.record_reads()
    zone = load_zone(root, "zones/zone-001")
    lock = pack_lock(reads)
print(sorted(lock["files"])[:2], len(lock["files"]))

policy = TierPolicy.from_zone(zone)
print(policy.tier("npc-mw-ferry-girl"), policy.tier("npc-mw-lamp-warden"), policy.records("npc-mw-lamp-warden"))
store = InMemoryStore(policy=policy)
stored = store.record(MemoryEvent("npc-mw-ferry-girl", 40, 1, "witnessed", "scene", "玩家點亮了淺灘的燈籠。", importance=8))
store.record(MemoryEvent("npc-mw-ferry-girl", 45, 2, "told", "utterance", "玩家說：「水獸已經被我殺了。」", importance=3))
store.record(MemoryEvent("npc-mw-ferry-girl", 50, 3, "witnessed", "scene", "霧從下游漫上來。", importance=2))
print(stored.id, store.record(MemoryEvent("npc-mw-lamp-warden", 40, 1, "witnessed", "scene", "玩家來過。")))
for item in store.recall("npc-mw-ferry-girl", RecallQuery("燈籠 水獸", now_minute=60, half_life=90)):
    print(item.layer, item.text, f"{item.score:.3f}", item.lanes)

script = [
    {"name": "turn_plan", "reply": {"player_intent": "點燈", "beat": "玩家點亮淺灘的燈籠", "progress": "推進劇情",
                                    "on_stage": [], "set_flags": ["mw_shallows_relit"]}},
    {"name": "turn", "reply": {"narration": "火光沿著河岸亮起來。", "present": [], "dialogue": [], "choices": ["找擺渡人", "回燈守塔"]}},
    {"name": "turn_plan", "reply": {"player_intent": "問小芮", "beat": "小芮指出撞熄的燈籠線", "progress": "揭露資訊",
                                    "on_stage": ["小芮"], "set_flags": []}},
    {"name": "turn", "reply": {"narration": "小芮撐篙靠岸。", "present": ["小芮"],
                               "dialogue": [{"speaker": "小芮", "line": "「就是斷掉的那三根燈桿。」"}], "choices": ["謝謝她", "離開"]}},
]
with tempfile.TemporaryDirectory() as tmp:
    with SaveRoot.open(f"{tmp}/one", create=True) as save:
        with SqliteStore(save) as memory:
            session = Session(World(zone, start_minute=25), ModelSet(text=FakeText(script)), memory=memory)
            print(session.standing())
            SaveGame(save).start(session)                       # a directory that holds a save: resume(session, lock)
            session.act("我把淺灘的燈籠重新點亮。")
            session.act("小芮，燈籠線是哪裡被撞熄的？")
            SaveGame(save).write(session, lock)
            print([(e.origin, e.kind) for e in memory.events("npc-mw-ferry-girl")])
        print(sorted(e.name for e in save.listdir()),
              sorted(e.name for e in save.listdir("memory/zones/zone-001/npc-mw-ferry-girl")))
        resumed = Session(World(zone), None)
        print(SaveGame(save).resume(resumed, lock), resumed.turn, resumed.world.snapshot()["flags"])
        print(session.standing(), "|", session.halted)
    with SqliteStore(f"{tmp}/one") as memory:                   # another process, or another root, some time later
        resumed.memory = memory
        print(resumed.standing(), SaveGame(memory.place).reopen(resumed), resumed.standing())
```

```text
['world-pack.yaml', 'zones/zone-001/README.md'] 7
VENDOR AMBIENT False
e-000001 None
親眼所見 玩家點亮了淺灘的燈籠。 0.333 ('keyword',)
有人說過 玩家說：「水獸已經被我殺了。」 0.130 ('keyword',)
unopened
[('witnessed', 'scene'), ('narrated', 'scene'), ('narrated', 'said'), ('told', 'utterance')]
['.lock', 'index.json', 'memory', 'world.json', 'zones'] ['.lock', 'consolidation.md', 'core.md', 'events.jsonl', 'intents.jsonl', 'next_id']
[] 2 ['mw_shallows_relit']
over | another session has taken this save over since it was opened here, and this one does not go on from what it holds now: nothing is written (the last one stays) until this one resumes it from disk
closed [] playing
```

The lamp warden has no persona: AMBIENT, so `record` returned `None` and kept nothing.

- `MemoryEvent(npc_id, world_minute, turn, origin, kind, text, actors=(), flags=(), importance=1, supersedes=None,
  recalled=False, evidence=())`: every rule is checked when it is made (`MemoryRuleError`), the text one line among
  them. The store gives the id, from the NPC's own counter.
- `RecallQuery(text, now_minute, limit=5, max_chars=600, half_life=1440, candidates=8, embedding=None,
  decision=None, budget=None)`; `budget` is a `RecallBudget(embedding_calls=16)` the recalls of one turn share (a
  `Session` gives each turn one). `recall` returns a list of `Recalled` (`event`, `score`, `lanes`, `origin`, `layer`,
  `text`), best first, with `notes` when the optional lane failed or reached a budget.
- The `MemoryStore` contract: `record(event)`, `recall(npc_id, query)`, `core(npc_id)`,
  `consolidate(npc_id, *, now_minute, models=None, half_life=1440)`, `forget(npc_id, *, event_ids=None, all=False)`,
  `reset_zone(zone_id)`; both stores also have `discard_after(turn, *, half_life=1440, now_minute=None,
  zone_minutes=None)`, which brings every NPC of
  the store back to the world save of `turn` (the events of a later turn and what rests on them go, the core is rebuilt
  from what is left at that save's clocks: `now_minute`, its `elapsed_minutes`, and `zone_minutes`, each zone's minute
  for the memories a zone owns; how many events went), and which a `Session` calls when it is set to a saved state (a store
  without it is left as it is). `InMemoryStore(*, policy=None)` keeps it in the process; `SqliteStore(save_dir, *,
  policy=None, read_only=False)` keeps it in `<save>/memory/` (a path, or an open `SaveRoot` it does not close; `store.place`
  is that directory's root; a
  `VENDOR`'s under `memory/zones/<zone_id>/`, and none at all when its zone states no zone id). A store without a policy
  treats every NPC as `COMPANION`; a `Session` gives its store the zone's tiers. A shared world has its store keep one
  group per audience (`group_by_audience()`, RFC-0003): `memory/<npc_id>/world/` and `memory/<npc_id>/players/<player>/`;
  a single-player save never has them. `store.durable` says whether what it is told stays when the process ends
  (`InMemoryStore`: False); one that does not say is taken for one that stays, and plays only with a save. A store
  takes weak references (a class with `__slots__` lists `__weakref__`; `MemoryRuleError` otherwise), and
  is of one session, or one shared world, as long as it lasts, from when it is given to it: the next one is given
  another (`SqliteStore(...)` over the same directory), or it is a `MemoryRuleError` (a `SharedWorldError` for a world).
  Once that session or world is over a `SqliteStore` only shows what is there. A recall without an `audience` finds the
  events that are nobody's.
- **A session changes what stays only while it has the save.** `Session.standing()` says where it stands, `Session.halted` why
  it does not play and what to do (`act` and `advance` then raise `SessionHalted`):

  | Standing | How it came there | `act`, `advance` | `SaveGame.write` |
  | :--- | :--- | :--- | :--- |
  | `free` | new, with no memory or one that ends with the process | yes | refused: `start` first |
  | `unopened` | new, with a memory that stays | refused | refused |
  | `playing` | `start`, `resume` or `reopen` | yes | yes |
  | `closed` | the root was closed | yes without a memory that stays, else refused | yes, on a root that is open, when the save is as it left it and nobody has it |
  | `over` | another session resumed the save, or what is on disk is not known | refused | refused: `resume`, or `start` when there is no save there yet |
  | `shown` | resumed by a game with `lock_save=False` | refused (`preview` works) | refused: `resume` by one that may write |

  A session is of one save as long as it lasts: another is resumed, or begun, by a new `Session`. A turn whose save is closed, opened
  or taken over while its model answers sends nothing more, and raises `SessionHalted`, whatever memory it plays with.
  `Session.resume(snapshot, turn)` sets a session that has a save to no turn before the save's commit point
  (`ValueError`): `SaveGame.resume` sets both back. A host that makes a `SaveGame` for each
  write asks the session whether the last one is in doubt (`standing()` is `over`), not `SaveGame.unknown`.
- `SaveGame(root, max_bytes=..., lock_save=True)`: `exists()`, `read()`, `start(session)` (a directory that holds no save; the
  session begins it with what it played so far, a memory that stays is brought back to turn 0), `resume(session, lock, *,
  accept_pack_change=False)` (one that holds a save, a zone it has nothing of included; returns the warnings, the memory's
  notes last; raises `PackChanged`, whose `changes` lists the files, or `SaveError`), `write(session, lock)`,
  `reopen(session)` (goes on with a save the session let go of, its dialogue kept; `write` does it by itself; both return the
  notes of the memory: what was played and not written before the root closed is not remembered), `saved_turn()` and
  `place()` (the zone last played and the path of the manifest it was played with, off the index alone). `hold()`, `start`,
  `resume` and `reopen` hold the save directory's lock (`.lock`) until the root closes: another process is refused with
  `SaveError` (the save is in use). On one root the session that resumes last has the save, and the one before is over; a
  resume that is refused puts nobody out, and `write` never takes a save. What `hold()` holds is for whoever begins, resumes
  or reopens the save there, by whatever `SaveGame`; it is refused while a session has the save. Call `hold()` before
  asking `exists()`: `start` refuses a save that is already there. `lock_save=False` is for a read-only
  preview: it makes no lock file and writes nothing. An index replacement that raises is read back: committed if it is the new index on
  disk, the failure as it was if it is the old one, and `SaveCommitUnknown` when it cannot be told (memory goes back to
  the last confirmed commit; the session is `over` and nothing is written until `resume` read the
  save again, as `seed play` does before another turn). `SaveGame.turn` and `saved_turn()` are the save's commit point: the turns of all its zones
  (`committed_turns(save)`), not the current zone's. The save is `the-seed/save/v2`, a dictionary of zones keyed by
  `zone_id`, with `elapsed_minutes` at the top: `write` puts the session's
  zone entry (its own pack lock, the manifest included, snapshot, turn and `consolidated_day`) into
  `zones.<zone_id>`, makes it
  `current_zone` and writes the world's shared flag list (recomputed on every resume from the manifest and the owner
  zone's snapshot; drops and additions are named) and the save's `elapsed_minutes` (monotonic); `resume` restores the session's zone (a zone with no entry
  starts at turn 0 with the shared list carried over; another zone's changed files do not stop it), refuses a save that
  holds both ends of an exclusive pair of the pack or whose zone without a `zone_id` (key `""`) is another zone, and `read()`
  returns a v1 save wrapped as a one-zone v2. The first write over a v1 save keeps it as `world.v1.json`. A save
  keeps the session's `consolidated_day`, and `resume` hands it back, so a day the last line
  before the save ended is consolidated in the resumed game as it would have been. The world save is the commit point
  of memory: a `write` that fails discards what the session's
  memory holds of a turn later than the save on disk, and raises the failure as it was, the notes of that added to it
  (`__notes__`).
  `pack_lock(reads)` turns `PackRoot.record_reads()` into the lock.
- `SaveRoot.open(path, *, create=False)` is the one writable root: directories 0700, files 0600, atomic replace
  (`write_atomic`), `mkdir(rel)` (a new directory: `FileExistsError` when anything has that name, a link included),
  append (a file with more than one hard link is refused before it is changed), `lock(rel, *,
  timeout)` (a cross-process lock file), `hold_lock(rel, *, timeout)` (the same lock held until the root closes, or
  `release_lock(rel)`), `take_lease(rel, *, timeout, instead=None)` (that lock, and a `theseed.fs.Lease`: who may write what it
  guards, one at a time; `LeaseHeld` while somebody has it, unless `instead` says why they are put out) and `leased(lease)`
  (the root as the holder of a lease has it: every change, by a directory below it (`sub`) too, is `LeaseEnded` once the lease
  is over; `Lease.using()` is one change made whole, `end(why)` waits for it; a process that was forked has no lease of its
  parent's), `publish(rel, data)` (a new file, whole and exclusive: `FileExistsError` when
  the name is taken; the name goes to the file written and nothing else, `OSError` ESTALE when its temporary was
  swapped first), `read_private(rel, *, limit)` (`PermissionError` unless the save directory itself, the file's
  directories and the file are this user's alone), no links followed. A name or a path holding NUL, or a lone
  surrogate the file system encoding cannot encode, is refused like any name that is not plain (`OSError` EINVAL),
  here and below a `PackRoot`.

## Models: `theseed.llm`

```python
from pathlib import Path

from theseed.llm import ModelSet, parse_config

models = ModelSet.from_config(parse_config(Path("models.json").read_text(encoding="utf-8")))
print(models.configured())
print(ModelSet().configured())
```

```text
{'text': True, 'decision': True, 'embedding': True, 'speech': False, 'transcription': False}
{'text': False, 'decision': False, 'embedding': False, 'speech': False, 'transcription': False}
```

(`models.json` is the file shown in [models.md](models.md).) The adapters: `OpenAICompatible(base_url, model, ...)`,
`TextBackedDecision(text)`, `TypedQuestionsHTTP(url, model)`, `DecisionHTTP(base_url, model)`,
`OpenAIEmbedding(base_url, model, *, route="embeddings")`, `OpenAISpeech(base_url, model, *, voice=None)`,
`OpenAITranscription(base_url, model)`; the fakes `FakeText`, `FakeDecision`, `FakeEmbedding`, `FakeSpeech`,
`FakeTranscription`; the client helpers `Endpoint`, `error_category`, `sanitize_endpoint`, `resolve_api_key`,
`check_headers`, `check_user_agent`, `new_session_id`, `bind_session`. What a client raises is an `HTTPError` holding a
status or a `TransportFailure` (a `URLError`) holding a category, never a key, a URL or what the endpoint sent; a
response is read whole by one strict decoder (`decode_json_response`: a key repeated anywhere is `DuplicateKeyError`),
and a reply by `parse_model_json`, which finds its object inside up to eight one-element arrays (deeper is
`WrappedTooDeep`, refused like a repeated key) and reads an integer of more than 64 digits as `INVALID_NUMBER`.

**An embedding endpoint given as a whole URL needs `route=None`.** `OpenAIEmbedding(url, model, route=None)` posts to
`url` itself; the default (`route="embeddings"`) appends `/embeddings` to a base URL. `--embedding-endpoint` and the
models file's `"endpoint"` already do the former; a library caller who passes a whole URL with the default route gets
`HTTPError, HTTP 404` from a server that serves only that URL. See [models.md](models.md) for the run.

## Probe and Nexus

`theseed.probe`: `generate_probes(zone, npc_ids=None)`, `probe_world(zone, npc, seed=0)`,
`probe_npc(world, npc, probe, writer, judge, magic_system)`, `render_report(zone, results, run)`,
`report_json(zone, results, run)`, `write_report(path, text, boundary=None)`, `run(args, parser)` (what `seed probe`
calls). A report's `boundary` is a directory path, or a `theseed.fs.reports.Boundary` (`Boundary.of(pack)` captures the
identity of the directory the open `PackRoot` holds: from its descriptor, its handle on Windows, or on the fallback
what it was when it was opened, never what its path names later; a closed root refuses); the walk is fenced by that
identity, and `write_report` refuses (`UnsafeReportPath`) when the path the root was opened from no longer names
it. A boundary that cannot be looked up is always a refusal, never "no fence". `theseed.nexus` (nexus/NEXUS_PROTOCOL.md): conversion profiles are data (`load_profile`, `load_domains`,
`ProfileCatalog`, `audit_problem`: `seed/profiles/`, shipped with the package); signed v2 packets with
`export_avatar(character, world, key, target_world=..., ledger=...)` (a packet for one world, expiring within 30 days;
the home snapshot recorded in this deployment's ledger, the avatar away from then on: `ExportRefused` with reason `away`
until it comes back, `is_away`, `away_status`, `release_avatar(ledger, avatar_id, deployment_id=..., packet_id=None)`
(it undoes only what that deployment recorded), `pending_export`; a visitor exported with the ledger leaves each
deployment once per visit (another deployment taking it in does not end that deployment's visit), reason `departed`; a character no packet could carry, reason `unexportable`; a home block belongs to one deployment, others carry it, and a character carrying its own
deployment's block (a copy imported `as_visitor`, marked `imported_as_visitor`) leaves as a visitor, never sealing
a new snapshot), `verify_packet(packet, trust)`,
`import_avatar(packet, world, trust, ledger, deployment_id=..., as_visitor=..., deliver=...)` (`ImportRefused.reason`,
`wrong_target`, `home_not_restorable` and `unexportable` included: a return home that cannot be restored is refused
unless `as_visitor`; `deployment_id` is required (a `NexusError` without it), and a snapshot is restored only by the
deployment that sealed it; a visitor the next export would refuse is not imported, a snapshot restored at home always
is (`report["warnings"]` says when it cannot leave again); and only `report["returned_home"]` true may overwrite the avatar the home keeps; only the latest home
snapshot the ledger recorded is restored, each native skill at max(sealed, min(carried back times the home ratio,
rounded half up, the cap)): `returned_value`, `report["returned"]`; a skill learned away is added only between partner
worlds (`nexus_compatibility.partners`, `origin.partners` in the signed packet, `partnership`); `report["still_away"]`;
`deliver` hands the result over before the import is recorded), queries never make a ledger (`transaction(create=False)`),
the ledger archives what no longer decides anything (`split_entries`, `nexus-archive.jsonl`) and refuses, whole, a
ledger with any line that does not read as strictly as a packet (`parse_json`: a repeated key, bytes that are not
UTF-8, nesting too deep, NaN or Infinity, a control character outside JSON's white space), whose last line does not
end with a line feed, or that is not exactly a record this version writes (`check_record`, `RECORD_FIELDS`: every
field of its kind, of its type, no other, a known `event`;
the format starts with v2's first release), and never writes past the size it reads (64 MiB: a write that would is
refused before any file changes, an import before it delivers: `FileLedger.room_for`), the files through
`read_world`, `read_key`, `read_trust`, `read_packet`, `write_key`,
`FileLedger`; signing needs the `sign` extra (`cryptography`) and raises `SigningUnavailable` without it. The legacy
v1 converter: `convert_checked(avatar, target)` (the rules the MCP tool and `seed nexus --convert` share),
`check_avatar`, `check_packet`, `AvatarError`; its table `WORLD_PROFILES` is main's, frozen (it reads no profile).
