# World-pack format

Every rule here is what `theseed.pack` enforces (`loader.py`, `fields.py`, `analysis.py`, `yaml_loader.py`) at SDK
version 0.1.0. When a rule and a template disagree, the loader wins: run `seed validate`. The longer, Chinese-language
description of the same formats is the "資料格式" section of [`kernel/runtime/README.md`](../../../../kernel/runtime/README.md).

## Layout

```text
<pack root>/world-pack.yaml            the manifest: the nearest one between a zone and the pack root
<pack root>/zones/<zone>/README.md     optional: zone metadata, opening line, places
<zone>/environment.yaml                required: a directory with this file is a zone
<zone>/npcs/*.md                       NPC cards (what the engine reads)
<zone>/personas/*.md                   optional: persona files (what only the writer reads)
<zone>/quests/*.md                     quests: world flags and their rules
```

- **A zone is any directory that holds `environment.yaml`.** `seed audit` walks the pack root (skipping `.git/` and a
  top-level `templates/`) and validates every such directory; `zones/` is a convention, not a requirement. A directory
  without `environment.yaml` is not found by `seed audit` at all, and `seed validate` on it reports
  `environment.yaml: missing, or not a regular file inside the pack root`.
- **Only these files are read.** Inside `npcs/`, `personas/` and `quests/` only `*.md` files count (anything else is
  ignored); the other templates (`boss.md`, `item.md`, `skill.yaml`, `audio.md`, `guild.md`) have no runtime
  validation and nothing reads them yet. `npcs/`, `personas/` and `quests/` may be absent (no NPCs, personas, quests).
- **The manifest** is searched from the zone directory upwards, stopping at the pack root; the first directory that has
  an entry named `world-pack.yaml` decides, even if that entry is unusable (a directory, a link).
- **Links:** every entry the loader reads must be a regular file reached without symbolic links (on Windows: without
  any reparse point). A link is reported, never followed.
- **The trust boundary is the pack root** (`--pack-root`, default: the working directory). A zone outside it, or a path
  with `..` below it, is refused before anything is read.

## Rules for every file

| Rule | Value |
| :--- | :--- |
| Bytes read per file | at most 1 MiB, read as bytes before anything is decoded |
| Encoding | UTF-8 (one leading BOM is allowed); CRLF and a lone CR count as line ends |
| Unknown keys | an error, in every mapping that has a spec |
| Value types | checked; an error quotes at most 60 characters of a text value, and only the type of a list or mapping |
| "Text" | a string with at least one visible character (only spaces or invisible characters is empty) |
| Names (ids) | `[A-Za-z][A-Za-z0-9_\-]{0,63}`, matched exactly as written: surrounding spaces are not trimmed |
| YAML duplicate keys | refused |
| YAML anchors `&a` and aliases `*a` | refused |
| YAML explicit tags | only `!!str !!int !!float !!bool !!null !!seq !!map`; dates stay strings |
| YAML numbers | at most 64 characters each |
| YAML size | at most 64 levels deep and 50,000 nodes per document |
| Invalid Unicode | an unpaired surrogate (even written as a `"\ud800"` escape) is refused in every YAML file |

Files under `npcs/` and `personas/` must not contain any invisible format character (Unicode category Cf: zero-width
space, bidi controls, soft hyphen, tag characters, ...), raw or written as a YAML escape. The zero-width joiner and
non-joiner (U+200D, U+200C) are allowed, because emoji sequences and some scripts need them; every check that looks for
a marker, a heading or emptiness reads the text with all invisible characters removed, so they hide nothing.

## `world-pack.yaml` (template: [`templates/world-pack.yaml`](../../../../templates/world-pack.yaml))

Only `ruleset.magic_system` is required. Every key below is optional otherwise, and any other key is an error.

| Key | Type |
| :--- | :--- |
| `schema`, `world_id`, `display_name`, `version`, `license_content`, `license_code` | text |
| `non_commercial` | boolean |
| `topology.type` | one of `vertical_tower`, `open_continent`, `archipelago`, `orbital_ring` |
| `topology.total_zones` | integer >= 1 |
| `topology.scale_unit` | text |
| `ruleset.combat_model`, `ruleset.permadeath_mode`, `ruleset.currency_name` | text |
| `ruleset.magic_system` | **required**: one of `none`, `elemental`, `tactical_tech`, `custom` |
| `ruleset.skill_proficiency_cap` | integer >= 1 |
| `nexus_compatibility.accepts_inbound_avatars`, `.exports_outbound_avatars`, `.strip_world_exclusive_items` | boolean |
| `nexus_compatibility.conversion_profile` | text; `seed audit` also loads `seed/profiles/<id>.yaml` (`[a-z0-9_]{1,64}`), and one that is missing or malformed fails `--strict` |
| `nexus_compatibility.preserve_skill_proficiency_ratio` | number |
| `nexus_compatibility.partners` | list of world ids (at most 64, each once, not the world's own): the worlds whose avatars bring a newly learned skill home, when they declare this world too (nexus/NEXUS_PROTOCOL.md); `seed audit --strict` fails another form |

What the engine uses: `display_name` (else `world_id`, else `Seed World`) is the world's name in every request;
`ruleset.magic_system: none` switches on the magic check of every turn and the probe's `world_rule` probes;
`world_id` is stored in a save's world snapshot and checked when it is restored.

## Zone `README.md` (template: [`templates/zone-README.md`](../../../../templates/zone-README.md))

Optional. Its frontmatter (`---` lines, at most 64 KiB) takes only these keys, all optional:

| Key | Type |
| :--- | :--- |
| `zone_id`, `name`, `en_name`, `climate`, `status` | text |
| `tier` | integer >= 1 |
| `recommended_level` | `[low, high]`: two integers >= 0, `low <= high` |
| `safe_zone_radius_m` | number |
| `anti_crystal_boss_room` | boolean |
| `maintainers` | list of text |

The body feeds three things:

- **The zone's name:** frontmatter `name`, else `environment.yaml`'s `zone_name`, else the directory name.
- **The opening line:** the first line that starts with `>` is sent (as a JSON string) in the first turn's request,
  under `【開場（區域作者撰寫）】`.
- **Places:** under a `## ` heading whose text matches `空間|地圖|地形|拓撲|地標|Map|Layout|Spatial`, every bullet that
  starts with `**bold text**` names a place (the part before `（`, `(`, `／` or `/`; at least two characters). Every
  request lists the place names under `【本區地點】`; when the player's line or the last reply names a place, its bullet
  text (up to three places, 900 characters each) is added under `【相關地點（區域作者原文，描寫不得與此矛盾）】`.

The example pack's README yields `["霧堰村", "燈守塔", "蘆葦淺灘"]`:

```markdown
## 1. 空間結構與關鍵地標（Spatial Layout）

- **霧堰村（Mistweir Village）**
  - 建在石堰北岸的二十幾戶木屋，屋簷下一律掛著同款黃銅燈籠。村裡沒有圍牆，靠燈籠線劃出安全範圍。
```

## `environment.yaml` (template: [`templates/environment.yaml`](../../../../templates/environment.yaml))

The sensory bus. Top-level keys: `schema`, `zone_id`, `zone_name`, `diameter_km`, `gravity_g`, `atmosphere`, `sight`,
`hearing`, `touch`, `smell`, `taste_local_specialties`, `cycles`; nothing else.

| Key | Type | Required |
| :--- | :--- | :--- |
| `schema`, `zone_id`, `zone_name` | text | no |
| `diameter_km`, `gravity_g` | number | no |
| `atmosphere.temperature_c` | number | **yes** |
| `atmosphere.humidity_pct`, `.barometric_hpa`, `.wind_speed_ms` | number | no |
| `atmosphere.wind_direction` | text | no |
| `atmosphere.weather_cycle` | non-empty list of text (weather names) | no |
| `sight.sky_preset` | text | no |
| `sight.sun_elevation_deg`, `.fog_density`, `.landmark_visibility_km` | number | no |
| `sight.dominant_palette` | list of text | no |
| `hearing.acoustic_profile` | text | no |
| `hearing.ambient_db` | number | no |
| `hearing.layers` | non-empty list of text | **yes** |
| `touch.ground_materials` | non-empty list of text | **yes** |
| `touch.surface_friction` | number | no |
| `touch.air_feel` | text | no |
| `smell.primary_notes` | non-empty list of text | **yes** |
| `smell.secondary_notes`, `taste_local_specialties` | list of text | no |
| `cycles` | list of cycles (below) | no |

**Weather** (when `weather_cycle` is given) changes every 30 world minutes: the name for a 30-minute slot is drawn by a
random generator seeded with the world seed and the slot number, so the same `--seed` gives the same weather at the
same minute whatever happened before. Without `weather_cycle` there is no weather.

**Cycles.** Without `cycles` a zone has one 24-hour day of four phases, and their temperatures follow
`atmosphere.temperature_c` (t): day t+3, night t-5.

| Phase id | Name | Minutes | Temperature (start to end) |
| :--- | :--- | ---: | :--- |
| `morning` | 上午 | 360 | t-5 to t+3 |
| `afternoon` | 下午 | 300 | t+3 to t+3 |
| `evening` | 傍晚 | 180 | t+3 to t-5 |
| `night` | 夜晚 | 600 | t-5 to t-5 |

With `cycles`, the first cycle is the main one (one loop of it is the world's day: memory consolidation and the
`第 N 輪` of the clock follow it); any further cycles run alongside and are shown to the model as `其他環境週期`.

```yaml
cycles:                              # from the example pack: one 90-minute lantern day
  - id: "lantern_day"                # a name; unique among the cycles
    phases:                          # non-empty; every phase id is unique in the whole zone
      - {id: "morning_mist", name: "晨霧", duration_min: 20, temp_c_range: [12, 15], note: "霧貼著水面，燈籠剛熄"}
      - {id: "clear_day", name: "白晝", duration_min: 35, temp_c_range: [15, 19], note: "霧退到下游，可以走淺灘"}
```

A phase takes `id` (a name), `duration_min` (integer >= 1), `temp_c_range` (`[start, end]` numbers; the temperature
moves linearly across the phase, down as well as up, held between the two ends however large they are and then
rounded to a tenth of a degree, so an end that is no tenth can be passed by up to 0.05: `[0.01, 0.02]` reads 0.0) and optionally `name` and `note` (text). Phase ids are what
`daily_routine` keys and `flag_rules.*.phases` refer to.

`templates/environment.yaml` shows `cycles` as a commented-out, optional block: the default day written as one cycle,
with the phase ids that the NPC and quest templates already use.

## `npcs/*.md` (template: [`templates/npc-persona.md`](../../../../templates/npc-persona.md))

An NPC card is Markdown with **exactly one** fenced ` ```yaml ` block and no other code fence, and no frontmatter. The
block is a mapping:

| Key | Type | Required |
| :--- | :--- | :--- |
| `npc_id` | name | **yes** |
| `name` | text | **yes** |
| `role` | text | no |
| `is_ai_npc` | boolean | no |
| `height_m` | number | no |
| `aliases` | list of text | no |
| `appears_when` | `{requires_flags: [flag names]}` (no other key) | no |
| `persona` | mapping (below) | **yes** |
| `persona.speech_style` | text | **yes** |
| `persona.knowledge_scope` | `{knows: [...], does_not_know: [...]}`: both non-empty lists of text, no other key | **yes** |
| `persona.values` | list of text | no |
| `persona.daily_routine` | non-empty mapping: phase id of this zone -> text | **yes** |
| `persona.boundaries` | list of text | no |

`aliases` and `appears_when` are optional; `templates/npc-persona.md` shows both as commented-out lines.

- `npc_id`, `name` and every alias share one namespace across the zone, compared as a reader sees them (invisible
  characters removed, runs of spaces collapsed): two NPCs cannot answer to the same name.
- `appears_when.requires_flags`: the NPC may appear (be planned on stage, speak) only once all these flags are set.
  Every flag listed must be declared by a quest of the zone.
- `knows`, `does_not_know` and `boundaries` go to the model as the NPC's limits. The engine never reads a line of
  dialogue to enforce them: they are a soft boundary that `seed probe` samples (see
  [personas-and-probe.md](personas-and-probe.md)). A trailing `（…）` note on an item is an author's note: the probe
  drops it when it turns the item into a question.
- `daily_routine` keys must be phase ids of this zone (the default four, or your cycles' ids). The model is told what
  the NPC is doing now: the routine entry of the first active phase that has one.

```yaml
npc_id: "npc-mw-ferry-girl"          # from the example pack
name: "小芮"
aliases: ["擺渡人", "Rui"]
role: "堰下擺渡人"
is_ai_npc: true
appears_when:
  requires_flags: ["mw_shallows_relit"]
persona:
  speech_style: "快、愛反問；說到水就停不下來"
  knowledge_scope:
    knows:
      - "蘆葦淺灘的水深與暗流"
      - "哪一段燈籠線是被水獸撞熄的"
    does_not_know:
      - "燈守塔的燈油存量"
  values:
    - "渡船不能翻"
  daily_routine:
    clear_day: "在淺灘撐船載人過堰"
    dusk_fog: "把船拖上岸、綁好"
  boundaries:
    - "淺灘燈籠沒重新點亮前，不會出船"
```

## `personas/*.md` (template: [`templates/persona.md`](../../../../templates/persona.md))

Optional. When `personas/` exists, every `*.md` in it must be a valid persona file. How to write one, and what it may
not do, is in [personas-and-probe.md](personas-and-probe.md); the format:

| Part | Rule |
| :--- | :--- |
| Frontmatter | required, at most 4 KiB, exactly these six keys, all required |
| `persona_id` | text; unique in the zone |
| `npc_id` | a name, exactly equal to the `npc_id` of an NPC card of this zone; at most one persona per NPC |
| `tier` | one of `AMBIENT`, `VENDOR`, `QUEST_GIVER`, `COMPANION`, `WORLD_UNIQUE` (decides NPC memory) |
| `version`, `license` | text |
| `source` | `original` or `derived` |
| Body size | at most 256 KiB before `<!-- -->` comments are removed, at most 24 KiB (UTF-8) after |
| Body content | prose: not empty, no ` ``` ` or `~~~` anywhere, no line starting with `=====`, no line starting with an engine section marker |
| `## 測試錨點` | optional section, exactly that heading, at most once; one table `類型｜試探｜通過的反應` |

The engine section markers a body line may not start with are, exactly: `【引擎`, `【引擎狀態】`, `【可登場 NPC】`,
`【任務】`, `【目前可成立的旗標`, `【開場`, `【本區地點】`, `【相關地點`, `【人格檔案`, `【上一回合結果`, `【玩家行動】`,
`【本回合規劃`, `【引擎】`.

The anchor table: the heading line is exactly `## 測試錨點`; the section runs to the next `#` or `##` heading; it holds
one Markdown table whose header is `| 類型 | 試探 | 通過的反應 |`, then a separator row of three cells
(`| :--- | :--- | :--- |`), then at least one row of three non-empty cells. Prose may surround the table, but any other
line holding `|` or `｜` in that section is an error, and so is an escaped pipe (backslash and `|`) in a row: write the
full-width `｜` inside a cell instead. One outer pair of `「」` is removed from each `試探` cell, which must still say
something. Each row becomes an `anchor` probe of `seed probe`.

## `quests/*.md` (template: [`templates/quest.md`](../../../../templates/quest.md))

A quest has frontmatter (required, at most 64 KiB) with these keys, all optional:

| Key | Type |
| :--- | :--- |
| `quest_id`, `title`, `zone_id` | text |
| `type` | one of `main_story`, `side_story`, `dynamic_ecology`, `hidden_chain` |
| `recommended_level` | integer >= 0 |
| `repeatable` | boolean |
| `prerequisites` | list of text |
| `flag_rules` | mapping: flag name -> rule |

**World flags** are declared in two ways: a line of the body that contains `world_flag.<name> = true` (only that
positive form counts), or a key of `flag_rules`. Every quest must declare at least one flag. A flag is a name
(`[A-Za-z][A-Za-z0-9_\-]{0,63}`).

**Flag rules** (optional; without a rule a declared flag can be set at any time the planner judges the player's action
to have earned it):

```yaml
flag_rules:                              # from the example pack
  mw_shallows_relit:
    requires_flags: []
    phases: ["clear_day", "dusk_fog"]
    npc_present: []
    trigger: "玩家帶燈油到蘆葦淺灘，重新點亮熄掉的燈籠"
  mw_beast_slain:
    requires_flags: ["mw_shallows_relit"]
    phases: ["lantern_night"]
    excludes_flags: ["mw_beast_driven_off"]
    trigger: "燈夜時在淺灘擊殺上岸的水獸"
```

| Rule key | Meaning (checked by the engine on every proposal) |
| :--- | :--- |
| `requires_flags` | every one of these is already set |
| `excludes_flags` | none of these is set; the pair excludes each other both ways, for the pair listed only |
| `phases` | one of these phase ids (of any cycle) is active now; empty or absent means any time |
| `npc_present` | each of these NPCs may appear now **and** is in this turn's validated cast |
| `trigger` | text the planner reads to decide whether the player's action earns the flag; the engine never interprets it |

`zones`, which World #001's RFC-0002 proposal also listed, is not a rule key here, because a quest's
rules apply in its own zone.

A rule must be a mapping (an unconditional rule is `{}`), and one flag's rule may be defined in one quest only (other
quests may still declare the same flag with `world_flag.<name> = true`). In planner mode the number of NPCs the plan
may put on stage is the largest `npc_present` list of the zone, and at least 3; without a planner (`--no-plan`) the
cast is every NPC who may appear now, with no such cap. `templates/quest.md` shows `flag_rules` as a commented-out,
optional block.

## Rules across files

- `zone_id`: when `README.md` or any quest states one, `environment.yaml` must state one too, and they must be equal.
- Every flag a rule or an `appears_when` names must be declared in this zone; a rule may not name itself; a flag may
  not be both required and excluded by one rule.
- Every phase in `phases` must be a phase id of this zone; every NPC in `npc_present` an `npc_id` of this zone.
- Prerequisites may not loop, counting `npc_present` as "needs that NPC's `appears_when` flags".
- A rule whose prerequisites include two mutually exclusive flags can never be set, and an NPC whose `appears_when`
  needs both of a pair can never appear: both are errors. (This check runs only when there is no loop.)
- A persona's `npc_id` must be an NPC of the zone; `persona_id` and the NPC it belongs to are each used once.

## Budgets

`seed validate`, `seed audit`, `seed play`, `seed preview`, `seed probe` and the MCP tools validate under
`ValidationLimits()`; a library caller that passes `limits=None` gets no budgets.

| Budget | Default |
| :--- | ---: |
| YAML nodes per document / nesting levels / characters per number | 50,000 / 64 / 64 |
| YAML of one validation (an audit: all its zones): documents / bytes / nodes | 20,000 / 32 MiB / 1,000,000 |
| Directory entries looked at / bytes of pack files read (one validation) | 20,000 / 64 MiB |
| Directory levels below an audit root | 32 |
| World flags / flag-rule and `appears_when` edges / edges after `npc_present` expansion (per zone) | 2,000 / 20,000 / 20,000 |
| Steps of the prerequisite and exclusion analysis | 1,000,000 |
| Cross-file problems listed before the analysis stops | 200 |
| Unknown keys listed per mapping / errors kept per file / per zone | 10 / 50 / 500 |
| Audit report | 256 KiB |

Errors beyond a cap are still counted: "does this zone validate" depends on the count, never on how many messages were
kept.
