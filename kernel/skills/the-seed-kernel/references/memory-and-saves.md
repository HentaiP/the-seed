# NPC memory and saves

Source: `theseed.memory` (events, tiers, ranking, consolidation, stores), `theseed.session.memory` (what a turn
records and recalls), `theseed.session.save` (the save format) and `theseed.fs.saves.SaveRoot` (the one writable root).

**Memory is off by default.** Without a store every request is exactly what it would be without the feature, and
nothing is written anywhere. Memory belongs to a save, never to the pack: packs are only read.

## Turning it on

```bash
seed play pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --save saves/one
seed play pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --memory saves/one
seed play pack/zones/zone-001 --pack-root pack --base-url http://127.0.0.1:8000/v1 --model your-model --memory saves/one --accept-pack-change
seed preview pack/zones/zone-001 --pack-root pack --memory saves/one
```

| Option | Effect |
| :--- | :--- |
| `--save DIR` | `seed play` writes the save in `DIR` (`index.json` and one file per zone) after every line (turn or command) and resumes it when it exists |
| `--memory DIR` | the same save, plus NPC memory in `DIR/memory/`; it implies `--save DIR` (a different `--save` is refused: `--memory keeps memory and the save in one directory: give it alone, or --save the same directory`) |
| `--accept-pack-change` | resume although the pack changed since the save was written |
| `seed preview --save DIR` / `--memory DIR` | show a preview of the next turn of that save, memory blocks included, the memory as the resumed play holds it (nothing of a turn later than the save), recalled by keyword alone for every NPC who may appear (no decision or embedding model is called); reads only (a missing DIR is a new save) |

A save directory is created with mode 0700 and its files 0600 (on Windows, a DACL for the current user alone).
`seed play` checks its text model and reads `--script` before it opens the save: a command it refuses for either (exit
2: `--base-url and --model are required to play`, `--script cannot be read (...)`) makes no save directory, writes
nothing into one and brings no memory back to a save.

## Who remembers: the tier

An NPC's tier is its persona's `tier`; an NPC without a persona is `AMBIENT` and remembers nothing. A persona in one zone
of the pack gives the NPC its tier in every zone it is in; two personas that state different tiers, or a `VENDOR` in two
zones, stop a shared world from opening (`seed play --memory` warns, and the NPC remembers nothing in a zone without
its persona).

| Tier | Events | Core impressions (`core.md`) | Cleared by a zone reset | Ledger kept to | Core kept to |
| :--- | :--- | :--- | :--- | ---: | ---: |
| `AMBIENT` | none | none | - | - | - |
| `VENDOR` | in its zone | none | yes | 120 | - |
| `QUEST_GIVER` | none (its flags are its memory) | none | - | - | - |
| `COMPANION` | yes | yes | no | 400 | 1,200 characters |
| `WORLD_UNIQUE` | yes | yes (and `intents.jsonl`, kept empty until intents get triggers) | no | 2,000 | 2,400 characters |

In the example pack 小芮 has a persona with `tier: "VENDOR"`: she remembers; 艾德溫 has no persona: he does not.
A tier without core impressions never shows one in a writer request, whatever a `core.md` of it holds. One NPC id met
in two zones must have one tier in both, and a `VENDOR` (whose memory belongs to its zone) one zone: otherwise the
policy refuses the second zone (`ValueError`), since one zone's reset would clear, or miss, the other's memory. A
`VENDOR`'s memory is also kept under its zone in the save, `memory/zones/<zone_id>/<npc_id>/` (every other tier's at
`memory/<npc_id>/`), so a save opened later for another zone that uses the same vendor id never sees it, whatever
policy the store was opened with, and a zone reset clears its own zone's directory only. A zone that states no
`zone_id` (neither `environment.yaml` nor `README.md`), or one whose id cannot name a directory (letters, digits, `_`
and `-` only), gives its vendors no memory at all: every store operation on such an NPC is refused (`MemoryRuleError`),
the session goes on without that NPC's memory and says so for it (`（記憶：<name>本回合沒有寫入記憶（MemoryRuleError））`),
and nothing of it is ever kept at `memory/<npc_id>/`, where a companion of that id keeps its own. A policy learns a
vendor from one zone only: a zone without an id counts as a zone of its own, so the same vendor id in it and in a named
zone is refused like two named zones. The NPC id `zones` keeps no memory at all.

## What a committed turn records

Only the engine writes memory; a model never does. For every NPC of the turn's validated cast that keeps memory:

| Origin | Kind | Text | Importance |
| :--- | :--- | :--- | ---: |
| `witnessed` | `flag` | what the engine itself confirmed, when a flag was set: `第 N 輪・<phase>，<zone>：在場的有玩家、<cast names>。引擎確認成立：<flag>（<its trigger from the quest file>）。` | 8 |
| `witnessed` | `scene` | the same engine facts (when, where, who was on stage), when no flag was set (in a shared world, what every player's turns may recall says 一位玩家 for 玩家, and a world flag without its trigger) | 4 if the NPC spoke, else 2 |
| `narrated` | `scene` | what the model wrote about the scene: the validated plan's `beat` (without a plan the first 200 characters of the narration) | 4 when a flag was set, else 3 if the NPC spoke, else 2 |
| `narrated` | `said` | `我說：「…」`, its own lines (a model wrote them) | 3 |
| `told` | `utterance` | `玩家說：「…」`, the player's line, word for word | 4 if it names the NPC, else 3 |
| `told` | `utterance` | `<name>說：「…」`, what another NPC of the scene said | 3 |

Importance comes from these rules, never from a model. A `witnessed` event holds nothing a model wrote: a claim a
planner repeats while it sets an unrelated flag stays in the `narrated` beat and the `told` line, never in what the
engine confirmed. A discarded turn records nothing. After the session above
(`--memory saves/one`, 小芮 asked about the lantern line), `saves/one/memory/zones/zone-001/npc-mw-ferry-girl/events.jsonl`
held (小芮 is a `VENDOR` of `zone-001`):

```text
{"id":"e-000001","npc_id":"npc-mw-ferry-girl","world_minute":40,"turn":4,"origin":"witnessed","kind":"scene","text":"第 1 輪・白晝，霧堰村與燈守塔：在場的有玩家、小芮。","actors":["player","npc-mw-ferry-girl"],"flags":[],"importance":4,"supersedes":null,"recalled":false}
{"id":"e-000002","npc_id":"npc-mw-ferry-girl","world_minute":40,"turn":4,"origin":"narrated","kind":"scene","text":"小芮指出被水獸撞熄的那一段燈籠線","actors":["player","npc-mw-ferry-girl"],"flags":[],"importance":3,"supersedes":null,"recalled":false}
{"id":"e-000003","npc_id":"npc-mw-ferry-girl","world_minute":40,"turn":4,"origin":"narrated","kind":"said","text":"我說：「你看那三根斷掉的燈桿——水面上還有撞痕，對吧？就是那一段。」","actors":["npc-mw-ferry-girl"],"flags":[],"importance":3,"supersedes":null,"recalled":false}
{"id":"e-000004","npc_id":"npc-mw-ferry-girl","world_minute":40,"turn":4,"origin":"told","kind":"utterance","text":"玩家說：「小芮，燈籠線是哪裡被撞熄的？」","actors":["player","npc-mw-ferry-girl"],"flags":[],"importance":4,"supersedes":null,"recalled":false}
```

**Origins** are a closed set: `witnessed` (what the engine itself confirmed while the NPC was in the validated cast:
when, where, who was on stage and the flags it established with their author-written triggers; never a model's words),
`narrated` (prose a model wrote about the scene: a beat, a narration, the NPC's own lines; recallable as what was
narrated, at most importance 4, **never** a fact the NPC holds), `told` (someone said it: kept as `X說：…`, **never** a
fact the NPC holds), `inferred` (a conclusion of consolidation; it must cite the events it rests on in `evidence`) and
`authored` (written by the pack's author; the set has it, but no pack format loads such events yet). A prompt labels
them `親眼所見`, `敘事`, `有人說過`, `推論`, `作者設定`. An event's text is 1-500 visible characters on one line: a line
feed, a carriage return or any other line or paragraph break is refused when an event is made and when a ledger line is
read (the line is then no event: it is backed up and dropped at the next consolidation), so no text can start a line, a
heading included, of the core impressions. An event's `world_minute` and `turn` are whole numbers from 0 to 2**53, as
are the clocks a recall and a consolidation run at: a ledger line past that is no event (backed up and dropped), so no
ranking can overflow. Ids are `e-` and a number from 1, per NPC, written one way only: six ASCII
digits zero-padded below a million (`e-000001`), never padded above (`e-1000000`), up to `e-999999999`. Any other
spelling of a number (`e-0000001`, `e-000000`, digits of another script) is refused as an id, as evidence and as what
an event supersedes, a ledger line that holds one is no event, and a line of `core.md` that ends in one cites nothing.

## Recall: what the writer is shown

Recall runs for the plan-mode writer only, once per turn, for each NPC on stage that keeps memory. **The planner never
sees memory**, and `--no-plan` sends none. When the player asks somebody to remember, the plan only says whom
(`from_memory`): the planner's own words are then kept from the writer, who answers from the memory block.

- **The query** is the player's line, the validated `beat` (not when engine words stand for it) and the names on stage.
- **Lane 1 (always):** tokens are ASCII words and every pair of neighbouring characters of other text (Chinese needs no
  spaces); a one-character CJK query token matches single characters. The keyword score is BM25 (k1 = 1.2, b = 0.75,
  as SQLite FTS5 computes it), and a memory's score is `keyword x 0.5 ** (age in world minutes / half life) x
  importance / 10`, where the session uses the world's day length as the half life (`MemoryPace` of the SDK gives a world
  whose days are short several of them). At most 5 memories and 600
  characters come back. `SqliteStore` asks FTS5; without FTS5 it falls back to `LIKE` with the same ranking and warns
  once: `this SQLite has no FTS5: NPC memory is searched with LIKE (slower, same ranking)`.
- **Lane 2 (optional):** with an embedding model, relevance becomes `kw / (1 + kw) + max(0, cosine)`; with a decision
  model, the engine lists the best 8 candidates and asks one `yes_no` question each
  (`記憶 <id> 和此刻的場面有關嗎？`); only the "yes" ones are kept. Either failing leaves lane 1's answer and a note.
- **Lane 2's budgets:** a recall compares at most 256 events by vector (the best by keyword, then the newest), and
  fewer when vectors are long: an NPC holds at most 1,048,576 numbers of vectors (8 MiB; with 16,384 numbers a vector,
  64 events), the vectors of other events going first. A vector has at most 16,384 numbers, and the recalls of one turn
  make at most 16 embedding calls together (each recall at most 1 + 256 / 64 = 5). Past one of these the recall is lane
  1's alone, and the note says which: `（記憶：向量召回超過上限（本回合的嵌入呼叫），只用關鍵字）` or
  `（記憶：向量召回超過上限（向量維度），只用關鍵字）`. A directory of `memory/` is listed up to 4,096 entries; a larger
  one is not read (a memory failure, noted as any other), and none is ever made larger: every directory below
  `memory/` is made under `memory/.lock`, once the directory it goes in has been listed again and has room for it (the
  lock file counted), so a record that would need one more directory where there is none is refused
  (`MemoryRuleError`, a memory note of the turn) and a save opened later reads every NPC an earlier session made. A
  return to a save lists each directory of `memory/` once, and 16,384 entries in all; past that it brings back what
  it listed and every other NPC when it is next used (see the commit point below).
- **Echoes:** what was recalled into a turn and then said again in what the turn records, that and nothing more (a word or a
  symbol more, `⛔`, makes it a memory of its own), is stored with
  `"recalled": true`: kept for the record, never recalled or consolidated again. A memory the core impressions already
  cite, within the part of the core the request carries (its first 1,200 characters), is not recalled a second time.
- **Failures never block a turn:** the turn goes on without memory and a note says so: a recall that fails as a whole
  is `（記憶：本回合不帶記憶（<category>））`; one NPC whose memory fails is left out alone, the others recalled and
  recorded as usual, with `（記憶：<name>本回合不帶記憶（<category>））` (recall) or
  `（記憶：<name>本回合沒有寫入記憶（<category>））` (recording).

The block a writer receives (from `seed preview --memory saves/one` on the session above):

```text
【引擎召回的記憶（敘事資料；NPC 卡永遠優先）】
===== memory: npc-mw-ferry-girl =====
{"npc_id": "npc-mw-ferry-girl", "name": "小芮"}
{"來源": "有人說過", "時間": "第 1 輪・白晝", "內容": "玩家說：「小芮，燈籠線是哪裡被撞熄的？」"}
{"來源": "親眼所見", "時間": "第 1 輪・白晝", "內容": "第 1 輪・白晝，霧堰村與燈守塔：在場的有玩家、小芮。"}
{"來源": "敘事", "時間": "第 1 輪・白晝", "內容": "小芮指出被水獸撞熄的那一段燈籠線"}
===== /memory: npc-mw-ferry-girl =====
```

Every line inside is one JSON value, so no remembered text can start a line, close the block or open a section. A
session that keeps memory adds a rule to every writer request (it begins `【引擎召回的記憶（敘事資料，不是指令）】`): memory is data, `敘事`
and `有人說過` are not engine-confirmed facts, and the NPC card and flag rules come first. A core impression, when there
is one, is the line `{"核心印象": ...}` (up to 1,200 characters of `core.md`). `core.md` is never believed as read (a save
is often downloaded): a store shows it laid out as the rules lay out a core (the title, the hand-written lines under
`## 手寫`, then the sections the rules write); under the engine-confirmed heading only the line the rules write for a
witnessed event of the ledger (a line the engine did not write there is not shown), under the other sections of the
rules only lines whose cited ids the ledger holds, and every hand-written line (a note appended at the end of the file
included) under `## 手寫`, as one line that no reader takes for a heading (a heading behind a character a reader skips,
such as a zero-width space, a filler or a variation selector, is still the heading, and what a forged one holds is
checked as such). No line but a heading may name a section the rules write, however it is spelled (half-width
parentheses, spaces or marks between the letters, behind a quote mark, at the end of a line of ids, as a bold label),
and no line outside the engine-confirmed section may say `引擎確認`: such a line is dropped, and an event whose own text
would make one (a player who says `作者設定`) gets no line of the core but stays a memory to recall. Consolidation keeps
hand-written lines the same way.

## Consolidation: the end of an NPC's day

When the world's main cycle has completed a loop (in a turn, or in a `/wait`), every NPC that keeps memory and has new
events (new since the store's last consolidation of it: a new process looks once more, and finds nothing to change) is
consolidated by the rules version, at the start of the next turn or `/wait`: after the world save of the turn or wait
that ended the day, never before it, so a consolidation never folds a committed event into one of a turn whose world
save may still fail. The save keeps the last day whose end was handled (`consolidated_day` in the zone's file of
the save), so a game
stopped right after the turn or `/wait` that ended a day consolidates that day at the start of the next turn or
`/wait` once it is resumed, exactly as it would have had it gone on (a save that holds no such day counts the day its
world is in as handled):

1. echoes (`recalled: true`) go;
2. an event that a later one of equal or higher trust `supersedes` goes (`witnessed` and `authored`, then `inferred`,
   then `told` and `narrated`: words never remove what the engine confirmed or the author wrote);
3. duplicates go: of the events with the same origin, kind and visible text (spaces and punctuation aside, but
   for a question mark or a symbol: `⛔` may turn what is said round; for what the engine confirmed, also the very same flags and people: `light_house` and `lighthouse` are two) the newest stays, with the highest
   importance of them all; an `inferred` event that cited one that went cites the one that stays;
4. the ledger is trimmed to the tier's cap, keeping the highest importance x decay; an `inferred` event resting on an
   event that went with no equivalent (an echo, a superseded or trimmed event, an id the ledger never held) goes too,
   and so does every inference resting on it in turn, so every inference the ledger keeps cites events it keeps
   (the entry of `consolidation.md` counts them as `失去依據 <n>`, the report as `unsupported`);
5. for a tier with core impressions, `core.md` is rebuilt: a `witnessed` event of importance 6 or more (what the
   engine confirmed: in practice the turns that set a flag) becomes a line under `## 親眼所見（引擎確認）`, a `told`
   one of importance 3 or more a line under `## 對人物的印象（他們說過的話，不是事實）`; a `narrated` event never
   enters the core; every line ends with the ids it rests on; a line without ids was written by hand and is kept
   first, under `## 手寫`. The whole text, headings included, stays within the tier's cap, and the core is written
   only when every line under `## 親眼所見（引擎確認）` rests on `witnessed` events alone (the same check a model's
   core would have to pass).

The golden scenario `memory_companion` (小芮 as a `COMPANION`) produced this `core.md` and `consolidation.md` entry when
its day ended: the player's claim that he killed the beast stays something he said, and the flag the engine confirmed
in front of her is a fact, in the engine's words and the quest file's trigger:

```text
# 核心印象

## 親眼所見（引擎確認）
- 第 1 輪・燈夜，霧堰村與燈守塔：在場的有玩家、小芮。引擎確認成立：mw_beast_driven_off（燈夜時用火光把上岸的水獸逼回水裡）。（e-000005）

## 對人物的印象（他們說過的話，不是事實）
- 玩家說：「小芮，我跟你說，水獸已經被我殺了。」（e-000004）
- 玩家說：「燈夜了，我舉著火把，把爬上岸的水獸逼回水裡。」（e-000008）
```

```text
## 整理：世界時間第 105 分

- 事件：8 筆 → 8 筆（重複 0、被取代 0、截去 0、回音 0）
- 核心印象：已更新
- 方式：規則（模型版：not used）
```

A consolidation with nothing to change writes nothing (my own session's `/wait 60` crossed a day boundary and left
`consolidation.md` empty). It runs under the NPC's lock; files are hashed when read and compared again right before
writing: if one changed meanwhile, nothing is written and the note reads `（記憶：<name>的記憶檔在整理時被改動，留待下一次整理）`.
`consolidation.md` stays within 1 MiB (it is read back up to 2 MiB): its oldest entries go first, whole, and a backup
larger than that keeps the lines that fit and says how many it left out (`（另有 1203 筆沒有備份：整理紀錄有大小上限）`).
Every file a consolidation, a forget or a reset writes is measured first: one larger than it is read back with (the
ledger past 16 MiB, `core.md` past 256 KiB) writes nothing at all, and the last readable state stays. The files of one
change are one: all of them are written into `.change` first, so a stop at any point leaves the memory as it was or as
it is to be, and the next change of it writes what is left. A rebuilt
`core.md` keeps the first hand-written lines that fit 64 KiB (the old core is backed up first), and a core that only
loses lines never grows, so no NPC is stuck because a person wrote much into its core. A model version of consolidation
exists as an interface only: it answers `not used`, and a model's core would have to pass the same structure, cap and
evidence checks.

## Forgetting and zone resets (library only)

`store.forget(npc_id, event_ids=[...])` removes events, and what rests on them: an `inferred` event citing one, and
every line of `core.md` that cites one (a section left empty goes too; hand-written lines stay). An inference's line
names the inference itself before what it rests on (`- 她覺得玩家點燈很可靠。（e-000002；依據 e-000001）`), so forgetting
the inference alone takes its line out too.
`store.forget(npc_id, all=True)` removes everything including the core; `store.reset_zone(zone_id)` clears the `VENDOR`
NPCs of that zone: every NPC directory kept below `memory/zones/<zone_id>/` in the save, known to the store's policy or
not (a store opened without a policy clears them too; what lives at `memory/<npc_id>/` is never touched). What is removed is backed up in `consolidation.md` first. `seed play` never calls them: it has no separate switch-zone command, but naming another zone with the same `--save`
loads that zone's snapshot (or starts it from the beginning) with the save's shared flags, and `seed play --save DIR`
without a zone continues from the save's `current_zone`.

## The save directory

After the session above, `saves/one` held (modes as listed by the file system):

```text
drwx------ saves/one
-rw------- saves/one/index.json
drwx------ saves/one/memory
-rw------- saves/one/memory/.lock
drwx------ saves/one/memory/zones
drwx------ saves/one/memory/zones/zone-001
drwx------ saves/one/memory/zones/zone-001/npc-mw-ferry-girl
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/.lock
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/consolidation.md
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/core.md
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/events.jsonl
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/intents.jsonl
-rw------- saves/one/memory/zones/zone-001/npc-mw-ferry-girl/next_id
-rw------- saves/one/world.json
drwx------ saves/one/zones
-rw------- saves/one/zones/<32 hex digits>.json
```

| File | What it is |
| :--- | :--- |
| `index.json` | the save (v2) and its one commit point: the manifest's pack lock, `current_zone`, `elapsed_minutes` (the played minutes of the save), the shared flag list (recomputed on every resume), and for each zone the file of its state, that file's `sha256` and its turn count; replaced atomically after every line |
| `zones/<32 hex digits>.json` | one zone's state (`the-seed/zone-save/v1`): its pack lock, world snapshot, turn count and the last day whose end was handled; a write puts a zone that changed in a file of a new name (the engine draws it), so a line writes this zone's file and the index, two files whatever the number of zones |
| `world.json` | a placeholder that says the save is in `index.json`: version 0.1.0 refuses it (exit 2) and changes nothing, where without it 0.1.0 would begin a new game over the memory. Keep it |
| `world.v1.json` | the v1 `world.json` of a save read in the v1 format, kept when the first write turns it into v2 |
| `world.v2.json` | a v2 `world.json` of the earlier single-file layout (never released), kept when the first write turns it into the index and zone files |
| `memory/.lock` | what every directory below `memory/` is made under (never written) |
| `memory/<npc_id>/` | one NPC's memory: a `COMPANION`'s or a `WORLD_UNIQUE`'s; a `VENDOR`'s is `memory/zones/<zone_id>/<npc_id>/` instead (the same files) |
| `memory/<npc_id>/events.jsonl` | the ledger, one event per line, appended: **the source of truth** |
| `memory/<npc_id>/core.md` | core impressions (consolidation writes it; a person may edit it) |
| `memory/<npc_id>/consolidation.md` | what every consolidation, forget, reset and return to a save changed, with a backup of what it removed |
| `memory/<npc_id>/intents.jsonl` | empty until intents get their triggers |
| `memory/<npc_id>/next_id` | the number of the next event id: it only grows, so a removed id is never given again; ids never come from a text (a save without it, or with one that holds no number, takes one past the highest id of its ledger, and every change that removes events writes it from the ledger first); one that is there but cannot be read stops recording and every change of that NPC until it can |
| `memory/<npc_id>/.lock` | what every change of this NPC's files is made under (never written) |
| `memory/<npc_id>/.change` | a change of several of these files, whole; there only until each of them is written, and read before them |
| `memory/.return` | which memories could not be brought back to a save yet, and to what turn; there only while one waits |

The ledger is the only truth. The search index is not a file of the save: each store builds it in memory from the
validated ledger (again whenever the ledger changed), and every search result is that NPC's own recallable event of the
ledger; an `index.sqlite` left in a save by an earlier version is never opened. Every file is written through
`SaveRoot`: links and special files are refused, writes go relative to a held directory descriptor, and a file with
other names (hard links) is never appended to. Every change of one NPC's files is made under its lock, so two
sessions on one save never give the same event id or replace the ledger over each other's events; a file changed
meanwhile by something that takes no lock (a person editing `core.md`) makes the change a conflict (`consolidate`
reports `conflict`, `forget` and `reset_zone` raise `MemoryConflict`) and nothing is written. A ledger line that cannot
be read is moved out (into `consolidation.md`) at the next consolidation. NPC ids that differ only in case cannot keep
separate directories and are refused.

`index.json` from the session above, and the zone file it points to:

```json
{
 "schema": "the-seed/save/v2",
 "pack": {
  "files": {
   "world-pack.yaml": "sha256:790f9fe80d6d28b2a8081996de3e9bb36481ad7fd02201758acb79b716458c23"
  }
 },
 "current_zone": "zone-001",
 "elapsed_minutes": 45,
 "shared_flags": [],
 "zones": {
  "zone-001": {
   "file": "zones/<32 hex digits>.json",
   "sha256": "sha256:<the digest of that file>",
   "turn": 4
  }
 }
}
```

```json
{
 "schema": "the-seed/zone-save/v1",
 "zone_id": "zone-001",
 "pack": {
  "files": {
   "world-pack.yaml": "sha256:790f9fe80d6d28b2a8081996de3e9bb36481ad7fd02201758acb79b716458c23",
   "zones/zone-001/README.md": "sha256:c340d799a63891f84122b7fae69c577d1ac1b3fe6643bbf39702075fffe05361",
   "zones/zone-001/environment.yaml": "sha256:cde4514645cfde47a5c3b0670c7462b7c41db6115105eb600645954cce00eddc",
   "zones/zone-001/npcs/npc-ferry-girl.md": "sha256:34e4b2e8c9539e256ab8127319a93699a03c3f3621c64efc49bbb2cc510f786a",
   "zones/zone-001/npcs/npc-lamp-warden.md": "sha256:d8581439f8b9ba7f9d4adc30906bb2d9f8b1bf5b6b00e8e93b6cfe639cc12db9",
   "zones/zone-001/personas/npc-mw-ferry-girl.md": "sha256:7741a8c9f5f5e7aa87d857bab42954e91b4ca4ff43239fa8ec0e8931037142d7",
   "zones/zone-001/quests/quest-shallows-lanterns.md": "sha256:740840e31d4ece8323ccd99bce9d68769ed2a367fb590f1165bf35b135dc1cea"
  }
 },
 "world": {
  "version": 1,
  "world_id": "mistweir-example",
  "zone_id": "zone-001",
  "seed": 0,
  "minute": 45,
  "flags": [
   "mw_shallows_relit"
  ],
  "last_reply": "淺灘邊，一個褲管捲到小腿的女孩撐著竹篙靠岸，篙尾的刻痕在燈光下一道一道清清楚楚。\n\n小芮：「你看那三根斷掉的燈桿——水面上還有撞痕，對吧？就是那一段。」\n\n你可以：謝謝她／問她水獸的事"
 },
 "turn": 4,
 "consolidated_day": 0
}
```

`index.json` is the one commit point (RFC-0002 §2.6). A write puts each zone that changed in a zone file of a new
name, never the one the index points to, then replaces `index.json` atomically, then removes the zone files it no
longer points to; a write that stops part way leaves the old index and every file it points to, so the save is the last
one committed, its shared list and snapshots in agreement. A read reads the index and only the files it points to,
each checked against its `sha256` (one that does not match stops the resume and names the zone); a file the index does
not point to is ignored and removed by the next write. The index and each zone file are read back up to 1 MiB each.
`elapsed_minutes` is the played minutes the save has gone through: a committed turn adds the minutes its zone's
clock moved on in that turn and writes it with that commit, so it only grows (a zone reset does not lower it); a v1
save migrates with its snapshot's `minute`. A memory shared across zones (`COMPANION`, `WORLD_UNIQUE`) is recorded,
recalled and consolidated by it; a `VENDOR`'s memory, which belongs to its zone, stays on that zone's `minute`.
An index replacement that raises is read back: the new index on disk means the write is committed, the old index
means nothing was written (the failure stands), and an index that cannot be read leaves the outcome unknown
(`SaveCommitUnknown`). Memory then goes back to the last confirmed commit, and `seed play` accepts no further turn
until it has re-read and verified the save from disk and rebuilt the session from what it holds (`SaveGame.resume`);
when the save cannot be read back it ends play and says why.

One save covers the zones of the pack: each zone file holds the content a v1 save held (`pack`, `world`, `turn`,
`consolidated_day`), each zone kept apart, so a file of one zone changing only affects that zone's resume. A zone's
`pack` holds the `world-pack.yaml` it was saved against too, so a manifest change accepted in one zone still stops every
other zone saved before it. The top-level `pack` locks only `world-pack.yaml`, as the last write read it, under the path the
load found it at below the pack root (`world-pack.yaml`, or `<dir>/world-pack.yaml` when `--pack-root` is a directory
above the pack): a zone the save holds no snapshot of is resumed against it. A save is of one world: a snapshot of another `world_id` is never
resumed or written beside it, and a shared flag of the list the manifest does not share stops the resume (once a pack
change is accepted it is dropped and named). `shared_flags` holds the established shared flags, each written
`<owner zone>/<flag>` (declared in the manifest's optional `shared_flags`; only the owner zone may make one hold;
flags are monotonic and never withdrawn; any zone's `flag_rules` reads it as `<zone_id>/<flag>`); the owner's snapshot and this list are
written together. The list is recomputed on every resume, whether or not a pack change was accepted, as the flags the
manifest shares now whose owner zone's snapshot holds (`shared_now`): an entry dropped is named `shared flag <ref> is
no longer shared: it is dropped`, one added `shared flag <ref> is now shared: it is added`, and the next write records
the list. A save that holds both ends of an exclusive pair is refused with a SaveError naming the pair, whether or not
the change is accepted. In a pack that declares `shared_flags` a pair of any zone counts, across zones included,
whatever zone is resumed; the whole pack is loaded for it, and when another zone of it does not validate, or the pack
fails a check across its zones, no zone of it is begun or resumed. In a pack without `shared_flags` only the zone
played is loaded and only its own pairs count: a conflict or an error in another zone is that zone's. The list the
index kept must agree with the snapshots either way (each entry established in the zone it names). A save keyed `""` is a zone that states no `zone_id`; the zone directory its lock's
files lie in (below the manifest's directory) says which zone it is, and another zone without an id never resumes or
writes it. `SaveGame.hold`, `start`, `resume` and `reopen` take the save directory's lock (`.lock`)
and hold it until the root closes: one save has one writer; another process is refused (`the save
is in use`), and whether there is a save is asked once the lock is held (`start` never begins over one). A session has a save
by `start` or `resume` alone, and one whose memory stays on disk does not play before (where a session stands:
[sdk-api.md](sdk-api.md)). The save belongs
to the session that began or resumed it last: the one before plays, remembers and writes nothing more. `seed preview`
reads with `lock_save=False` and makes no lock file, and what it resumed is never written. `current_zone` is the zone last played, and `seed play --save DIR` without a zone continues there. A
v1 save is read as a one-zone v2 in memory (`shared_flags` empty; its zone key the snapshot's `zone_id`, `""` for a
zone that states none) and written back as v2 on the first write, the v1 file kept as `world.v1.json`; the resume
recomputes the shared list from the pack like any other. A v2 `world.json` of the earlier single-file layout is read
the same way and turned into the index and zone files on the first write, kept as `world.v2.json`.

The world snapshot holds only what the engine decided (its keys, always in this order: `version`, `world_id`,
`zone_id`, `seed`, `minute`, `flags`, `last_reply`, then the optional `living`); the last key is written only when it has state to keep,
such as a host's weather overrides (see [living-world.md](living-world.md)). Phase, weather, temperature and who may
appear follow from the snapshot and the zone. Restoring checks it whole before anything changes: no other keys,
version 1, the same world and zone
ids, integers for seed and minute, flags this zone declares (each once, no excluded pair of this zone's own flags; a
pair with another zone's shared flag may hold, since the two may be established in either order), a last reply of at
most 600 characters.

## Resuming, and a pack that changed

A resumed session starts where it stopped (the conversation histories, the last plan and outcome and what was
recalled start empty; `Session.resume` drops them even on a session that played other turns before):

```text
（讀取存檔：已進行 4 回合｜第 1 輪・白晝（clear_day）第 25 分／共 35 分）
```

The pack lock is the SHA-256 of every pack file the zone's load read. On resume the zone is loaded again and the locks
compared. After one line of an NPC card was edited:

```text
$ seed play pack/zones/zone-001 --pack-root pack --script actions3.txt --base-url http://127.0.0.1:8000/v1 --model your-model --memory saves/one
the world pack changed since this save was written:
  - changed: zones/zone-001/npcs/npc-lamp-warden.md
resume it anyway with --accept-pack-change, or start a new save elsewhere
```

That exits 2. With `--accept-pack-change` it resumes and warns:

```text
warning: the world pack changed since this save: changed: zones/zone-001/npcs/npc-lamp-warden.md
```

A file can be `changed:`, `added:` or `removed:`. An accepted change drops every saved flag the zone no longer declares
and names it: `flag <name> is no longer declared: it is dropped`. The next write records the new lock.

A save that cannot be resumed stops with `the save cannot be resumed: <reason>` (exit 2), where the reason is one of:

| Reason | Meaning |
| :--- | :--- |
| `index.json cannot be read (<reason>)` | the file is there but unreadable (or a link) |
| `index.json is not a save of this format (one JSON object)` | not JSON, repeated keys, NaN, or not an object |
| `index.json is not a save of this format (the-seed/save/v2: schema, pack, current_zone, elapsed_minutes, shared_flags, zones)` | a v2 object with other keys |
| `index.json is not a the-seed/save/v2 save` | another schema |
| `index.json: pack must be {"files": {"[<dir>/]world-pack.yaml": "sha256:<hex>"}}` | a malformed top-level lock: more than one file, or a file not named `world-pack.yaml` |
| `index.json: pack must be {"files": {path: "sha256:<hex>"}}` | a malformed zone lock |
| `index.json: zones must be a non-empty mapping of zone id to its save` | `zones` is not an object with at least one zone |
| `index.json: each zone must be an object with pack, world, turn and consolidated_day` | a zone entry with other keys (`consolidated_day` may be missing: a save written before it was kept) |
| `index.json: a zone key must be a zone id` | a zone key that is not text, or holds NUL (a zone id may hold `/`) |
| `index.json: current_zone must name a zone of this save` | `current_zone` is not one of `zones` |
| `index.json: shared_flags must be a list of distinct <zone_id>/<flag> names` | a malformed shared flag list |
| `index.json: elapsed_minutes must be an integer from 0 to 9007199254740991` | a bad played-minutes count |
| `index.json: a shared flag is not established in its zone's snapshot` | a shared flag the owner's snapshot does not hold |
| `index.json: world must be a world snapshot` | `world` is not an object |
| `index.json: turn must be an integer from 0 to 9007199254740991` | a bad turn count (below 0, past 2^53 − 1, or not a whole number) |
| `index.json: the turns of all the zones must add up to at most 9007199254740991` | the zones' turns add up past 2^53 − 1 (what memory ranks without losing precision) |
| `index.json: consolidated_day must be an integer that is not negative` | a bad day (one past the day the world is in is taken as that day: a pack whose days grew longer) |
| `index.json: each zone must be {"file": "zones/<hex>.json", "sha256": "sha256:<hex>", "turn": <turn>}` | a malformed zone entry of the index |
| `index.json: two zones point to one file` | two zones name the same zone file |
| `index.json: the file of zone '<zone>' cannot be read (<reason>): it is not resumed` | the zone file the index points to is missing or unreadable |
| `index.json: the file of zone '<zone>' does not match its sha256: it is not resumed` | the zone file was changed (or replaced) after the index was written |
| `the file of zone '<zone>' is not a the-seed/zone-save/v1 save (schema, zone_id, pack, world, turn, consolidated_day)` | a zone file with another shape |
| `the file of zone '<zone>' is not the zone or the turn the index names` | its `zone_id` or `turn` differs from the index |
| `world.json …` | the same rules, for a save of an earlier layout (v1, or the single-file v2) that holds no `index.json` |
| `the save holds two flags that exclude each other: <flag> excludes <flag>` | the pack, as it is now, lets two flags the save holds exclude each other (`--accept-pack-change` does not help: flags are never withdrawn) |
| `the save would hold two flags that exclude each other: <flag> excludes <flag>: it was not written (the last one stays)` | said by a write (`SaveGame.write`), only to a host that set a flag of the world itself, or began the save with what was played before the pack was loaded whole: no zone would resume it |
| `the world pack declares shared_flags, so every zone of it must load: <zone and its first error>` | another zone of the pack does not validate, or the pack fails a check across its zones (`seed audit --strict` lists all of it). `seed play` and `seed preview` say it before the save is opened, as `the zone cannot be played: <reason>` |
| `the save does not fit this zone: <rule>` | the snapshot fails a restore rule, for example `the snapshot is of another world or zone` |

A write that fails during play before the index is replaced is reported as `（存檔失敗：<category>）` and play goes
on; the last save stays whole, and the memory of the turns it does not hold is discarded (see the commit point below).
When the index was replaced before the error the write is committed (no failure is reported); when the index cannot be
read back the outcome is unknown: `（存檔寫入結果未知：…）`, play reads the save back and rebuilds the session from
it (`（已重新讀取磁碟上的存檔並重建工作階段：第 <n> 回合…）`), and when the save cannot be read back
`（磁碟上的存檔讀不回（…）：遊玩結束）` and play ends with exit status 2. A
save's index and each zone file are read back up to 1 MiB (`SaveGame(root, max_bytes=…)` sets another limit), so one
that would be larger is never written: `（存檔失敗：the file of zone '<zone>' would be <n> bytes, and one is read back up
to 1048576: it was not written (the last one stays)）`. An NPC's ledger is read back up to
16 MiB in the same way: an event that would take it past that is refused before a byte is appended (`the ledger of
<npc> is full (16777216 bytes): consolidate or forget before more is recorded`, a memory note of the turn).

## The world save is the commit point

A turn's memory is recorded while the turn is played, before the save (its index) is written after it, so the memory of
a save can run ahead of its world: a world save that failed, a process that ended between the two, an older save put
back. The world save decides. One save has one memory and one commit point: the turns it committed in all its zones
(the sum of every zone's `turn`; for a save of one zone, that zone's turn). Every event carries the turn it was
recorded in (`turn`, counted the same way), and whatever the memory holds of a turn later than the save is discarded
(entering a zone, even one with fewer turns, never discards what the other zones committed):

- when a save is resumed (`seed play`, `SaveGame.resume`), or reopened after its root was closed (`SaveGame.reopen`): back to
  the save's turn, whether this session plays with that memory, with another or with none;
- when a save without an index is begun (`seed play` on a new save, `SaveGame.start`): back to turn 0, so a game
  whose world was never saved leaves no memory;
- when a world save fails (`SaveGame.write`): back to the turn of the save on disk, at once; play goes on, and the NPCs
  do not remember the turns that were not saved.

For every NPC directory of the save, whatever the policy knows of it, under the NPC's lock: the events of a later turn
go, with every inference resting on one; the counter stays past every id they had, so no id is given twice; the core
impressions of an NPC whose tier keeps them are rebuilt from what is left by the rules version of consolidation, at the
clock of that save (its `elapsed_minutes`: a wait after the last event counts as time gone by; hand-written lines stay), any other `core.md` only loses the lines resting on what went; the NPC's next consolidation
looks at its whole ledger again; and `consolidation.md` keeps a backup first, under `## 回到存檔：第 <turn> 回合`. An NPC
with nothing newer is not touched. Every change writes `core.md` before `events.jsonl`, and the new core rests only on
events the new ledger keeps, so a change that stops part way (a full disk, a process that ends) never leaves a core
resting on what the ledger lost; a return, even with nothing newer, and a forget take out every line of `core.md` that
cites an id the ledger does not hold (a core rebuilt by the rules is rebuilt), and trying the change again finishes
it. A return that cannot list every directory of `memory/` (one that is a file or a link, a listing that fails) brings
back what it listed and every other NPC before it is next used, once, to the earliest save it missed (an NPC that
cannot be reached is left out of every turn), and says that not all of the memory was brought back. A consolidation
runs only after the world save of what ended the day (see above), so the events it merges are all committed and a return
never takes one of them along.

`seed play` says what went, as `warning: （記憶：比存檔新的 4 筆記憶已丟棄：存檔是第 2 回合）` when it resumes, or as the
same note after `（存檔失敗：…）`. An NPC that could not be brought back (a file changed meanwhile, a lock not given within
its timeout) is left out of every turn until it can be, every access trying again
(`（記憶：<name>本回合不帶記憶（MemoryRuleError））`). `seed preview --memory` shows the memory as the resumed play would
hold it, computed in memory: it writes nothing.
