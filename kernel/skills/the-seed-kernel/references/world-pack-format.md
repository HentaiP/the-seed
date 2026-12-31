# World-pack format

Every rule here is what `theseed.pack` enforces (`loader.py`, `fields.py`, `analysis.py`, `yaml_loader.py`) at SDK
version 0.2.0. When a rule and a template disagree, the loader wins: run `seed validate`. The longer, Chinese-language
description of the same formats is the "資料格式" section of [`kernel/runtime/README.md`](../../../../kernel/runtime/README.md).

## Layout

```text
<pack root>/world-pack.yaml            the manifest: the nearest one between a zone and the pack root
<pack root>/zones/<zone>/README.md     optional: zone metadata, opening line, places
<zone>/environment.yaml                required: a directory with this file is a zone
<zone>/npcs/*.md                       NPC cards (what the engine reads)
<zone>/personas/*.md                   optional: persona files (what only the writer reads)
<zone>/quests/*.md                     quests: world flags and their rules
<pack root>/items.yaml                 optional: what things there are, for every zone (trades.md)
<pack root>/trades.yaml                optional: what may change hands in every zone, or in some (trades.md)
<zone>/trades.yaml                     optional: what may change hands, and what a foe leaves, so many or from so many to so many (trades.md)
<zone>/routine.json                    optional: who is where when (living-world.md)
<zone>/events/*.yaml                   optional: events with stages (living-world.md)
<zone>/foes.json                       optional: whom a player may fight (fights.md)
```

- **A zone is any directory that holds `environment.yaml`.** `seed audit` walks the pack root (skipping `.git/` and a
  top-level `templates/`) and validates every such directory; `zones/` is a convention, not a requirement. A directory
  without `environment.yaml` is not found by `seed audit` at all, and `seed validate` on it reports
  `environment.yaml: missing, or not a regular file inside the pack root`.
- What a world does by itself, by its clock and weather, is in [living-world.md](living-world.md).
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
| `shared_flags.<flag>.owner` | zone id: the one zone that may make the shared flag `<flag>` hold (flags are monotonic: never withdrawn); other zones read it as `<zone_id>/<flag>` |
| `newcomer.carries` | 1 to 5 lines of at most 40 characters: what everybody has with them when they come to this world. In a pack with `items.yaml` what is counted is written as `{money: n, <item id>: n}`, alone or among the lines ([trades.md](trades.md)) |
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
`newcomer.carries` is optional. In a pack without [`items.yaml`](trades.md) the engine keeps no bag and no purse: what no text has named is not there, so without it somebody
new has nothing in their hands, and a model asked for their money makes a sum up. The lines go into `【玩家角色】` of the planner's
request and the writer's as `剛來到這個世界時帶著`: what was given away or found since is as the turns before say. They are the same for
every player, so they name no NPC with `appears_when`.
`shared_flags` is optional: each entry is `<flag>: {owner: <zone_id>}`. The flag is still declared by the owner zone's
quests (in `flag_rules` or the quest body); only the owner zone's engine may make it hold (once it holds it holds for good: there is no withdrawal), and any zone's
`flag_rules` may read it as `<zone_id>/<flag>`. A zone that is not the owner may not declare the bare name.
Without `shared_flags` a single-player game loads only the zone it plays: it does not know that an NPC of another zone may
not appear yet, and tells its models of a quest whose title names one (`seed audit` warns of such a title; a shared world,
which loads the whole pack, holds the quest back).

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
| `opening_quests` | list of `quest_id`s of this zone, each once: which quests the opening card of a server shows first, in this order (it shows five titles, and offers the first two). Without it the main story comes first, then the files' order |
| `near` | list of `zone_id`s, each once: the zones one step away. Said by one of the two it holds for both. A client shows them before the others; it opens no way and closes none |

The body feeds three things:

- **The zone's name:** frontmatter `name`, else `environment.yaml`'s `zone_name`, else the directory name.
- **The opening line:** the first paragraph of the first quotation (`>` lines, folded into one) before the first `## ` is sent
  (as a JSON string) in the requests of each player's first turn there (in a game of one: of its first turn), under `【開場（區域作者撰寫）】`, as players read it: without its emphasis marks, at
  most 600 characters. A quotation with a link anywhere in it is passed over, and so is one with nothing to be seen in it (spaces of any width). **It must be paragraphs of
  text and nothing else**: `**bold**`, `*italics*` and backquotes may be in them. One with anything else in it (a tag, a
  comment, `[a](b)`, a list, a block of code, a quotation) or with an HTML tag before it is not used, nor is one after it:
  the zone then has no opening, and the validation says which quotation it was and why.
- **What is Markdown** in it is what CommonMark says (`markdown-it-py`), the same for both: code (in a fence, or four spaces
  in), HTML comments and tags, and link definitions are nothing a model or a player is told; a comment is no part of a name or a heading
  either. A comment left open hides the
  rest of the page, as it does from a reader; a fence left open takes the rest of the file along, or of its list item. The
  validation says so, and what bullets went with it.
- **Places:** under a `## ` heading whose text matches `空間|地圖|地形|拓撲|地標|Map|Layout|Spatial`, every bullet that
  starts with `**bold text**` names a place (the part before `（`, `(`, `／` or `/`; at least two characters). Every
  request lists the place names under `【本區地點】`; when the player's line means a place, or the last reply names one,
  its bullet text (up to three places, 900 characters each) is added under
  `【相關地點（區域作者原文，描寫不得與此矛盾）】`, in the README's order. **It is sent before the player knows of the place
  and whatever flags hold**, so write nothing there that is still locked: the validation warns of `隱藏`, `解鎖`,
  `完成…後開啟` in it. A list item its author calls `隱藏` is nothing at all, with a name in bold (`**舊場（隱藏）**`,
  `**秘湯**：隱藏區`, `**秘湯**在山後（隱藏）`) or without (`隱藏區域`, `舊礦坑（隱藏）`), in a numbered list too: neither it nor what stands below it, or after it and
  further in, is sent, by itself or in the text of the place it stands under. `seed audit` lists the names it took for hidden
  (`note:`, after all errors and warnings). A list in a quotation names nothing. A bullet with an HTML tag beside its name is none either, and a paragraph with one is left out (the validation says
  which). The items of a numbered list name no places otherwise; the validation warns of a list that reads as if they did. A part of the name is enough in the player's line, by the letters alone:
  three characters in a row, the last two (`草原` for `蘆花草原`), or the one that says what it is, where a word ends with
  it: `木牌` for `牌子` and the other way round, 「那座橋」 or 「過橋」 for `舊石橋`. Which words agreed is said beside it
  (`對上的字`). What the line says beside such names is looked for in the text of the other places (`傳送門廣場` written in
  the text of `主城安全區`): three characters in a row that both have, anywhere (「我去傳送門」), two only where the player goes there or asks where it is
  (「去酒館」, 「酒館在哪」), never a number, an amount, a word in Latin letters or the name of an NPC. **Do not write of an NPC who
  is not always there** (`appears_when`) in a place's text: the validation warns of it. A name in Latin letters is met whole, or by its last word. The longest name wins where one holds another; two that are meant equally are both given, so give two
  places of a zone names that end differently. Endings that say no place in particular (`區域`, `附近`) and a
  last character that ends many words (`門`, `路`, `地`) do not count on their own. A name of one character (`塔`) is no
  place at all: the validation warns of it. In a zone with such a list, a definite place the player names that is written
  nowhere is told as not found this time, never as not existing; a zone without a list has no such rule. A word of the
  engine's own list of what is only there when an author wrote of it (`暗門`, `密道`, `密室`, `地窖`, `藏寶室`…) that the player
  says and nothing written has is named to both models as such.

The example pack's README yields `["霧堰村", "燈守塔", "蘆葦淺灘"]`:

```markdown
## 1. 空間結構與關鍵地標（Spatial Layout）

- **霧堰村（Mistweir Village）**
  - 建在石堰北岸的二十幾戶木屋，屋簷下一律掛著同款黃銅燈籠。村裡沒有圍牆，靠燈籠線劃出安全範圍。
```

## `environment.yaml` (template: [`templates/environment.yaml`](../../../../templates/environment.yaml))

The sensory bus. Top-level keys: `schema`, `zone_id`, `zone_name`, `diameter_km`, `gravity_g`, `atmosphere`, `sight`,
`hearing`, `touch`, `smell`, `taste_local_specialties`, `cycles`, `chimes`, `special_weather`, `weather_days`; nothing else.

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
| `chimes` | the bells that ring the time: [living-world.md](living-world.md#bells-that-ring-the-time-chimes) | no |
| `special_weather`, `weather_days` | weathers that never come by themselves, and the weather of some days: [living-world.md](living-world.md#the-weather-of-a-day-special_weather-weather_days) | no |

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
`daily_routine` keys and `flag_rules.*.phases` refer to. Give the phases of one cycle different names: models and players know a
phase by its name, and of two that have the same one a player who waits is told only how long it is until the first. A phase shorter than one move of a server's clock
(`play.world_clock_minutes`) may be passed over; the server's log names it at the start.

`templates/environment.yaml` shows `cycles` as a commented-out, optional block: the default day written as one cycle,
with the phase ids that the NPC and quest templates already use.

## `npcs/*.md` (template: [`templates/npc-persona.md`](../../../../templates/npc-persona.md))

An NPC card is Markdown with **exactly one** fenced ` ```yaml ` block and no other code fence, and no frontmatter. The
block is a mapping:

| Key | Type | Required |
| :--- | :--- | :--- |
| `npc_id` | name, and not `player` (what the engine calls whoever plays) | **yes** |
| `name` | text | **yes** |
| `role` | text | no |
| `is_ai_npc` | boolean | no |
| `height_m` | number | no |
| `aliases` | list of text | no |
| `periods` | the card at other times, each begun by flags: [living-world.md](living-world.md#one-card-several-times-of-a-life-periods) | no |
| `appears_when` | `{requires_flags: [flag names or <zone_id>/<flag> references], requires_any_flags: [two or more of the same], until_flags: [the same]}`, one or more of them, and with `until_flags` `afterwards`: a line of text (no other key) | no |
| `publicly_known` | boolean | no |
| `persona` | mapping (below) | **yes** |
| `persona.speech_style` | text | **yes** |
| `persona.knowledge_scope` | `{knows: [...], does_not_know: [...]}`: both non-empty lists of text, no other key | **yes** |
| `persona.values` | list of text | no |
| `persona.daily_routine` | non-empty mapping: phase id of this zone -> text | **yes** |
| `persona.boundaries` | list of text | no |

`aliases`, `appears_when` and `publicly_known` are optional; `templates/npc-persona.md` shows the first two as
commented-out lines and says when to use the third.

- `npc_id`, `name` and every alias share one namespace across the zone, compared as a reader sees them (invisible
  characters removed, runs of spaces collapsed): two NPCs cannot answer to the same name.
- The `name`s of a zone's NPCs also differ once folded (full-width letters, case and invisible
  characters set aside): a player's client knows an NPC by the name alone.
- `publicly_known: true`: whoever comes to this zone knows of this person and their name (a shopkeeper, a guard at the
  gate), so the play API may list the name before the player met them. It changes no cast, request or save. `seed audit
  --strict` refuses it for an NPC whose `appears_when` names a `player` scope flag, whose `name` holds the id, name or
  alias of another NPC with a condition, or of an unmarked NPC of the same zone, or whose `npc_id` has a card with a
  condition in another zone. A `name` that holds an unmarked NPC of another zone is a warning.
- A card without that mark must not give anyone away either: when its `name` holds the id, name or alias of an NPC with
  a condition (anywhere in the pack), it waits for the same flags, or for flags that need them. `seed audit --strict`
  fails naming both cards; a server that runs the pack only warns.
- `appears_when.requires_flags`: the NPC may appear (be planned on stage, speak) only once all these flags are set.
- `appears_when.requires_any_flags`: and only once one at least of these is set (as in a flag rule, below); both lists have
  to hold when both are written.
  Every flag listed must be declared by a quest of the zone.
- `appears_when.until_flags`: once any of these flags is set the NPC appears no more, for good (a flag never goes): not
  on the roster, not on stage, not in the play API's list, though the player met them. A `player` flag ends it for that
  player alone, a `scope: world` flag for everyone. They may be on stage in the very turn that sets it.
- `appears_when.afterwards` (with `until_flags`): one line, 120 characters at most, of what **anybody here** may say once they
  have left: where to, why, whether they come back (`跟著車隊往南邊去了，說好月底回來`). It is sent with the note that they
  are gone and nowhere before, and the models are told to say that and add nothing. Without it nobody can say where they
  went, but for what the turns before told; the validation reminds you. Several `until_flags` share the one line, so write
  one that holds whichever ended it.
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
| Frontmatter | required, at most 4 KiB, six required keys below plus optional `period`; no other keys |
| `persona_id` | text; unique in the zone |
| `npc_id` | a name, exactly equal to the `npc_id` of an NPC card of this zone; at most one base persona (no `period`) per NPC |
| `tier` | one of `AMBIENT`, `VENDOR`, `QUEST_GIVER`, `COMPANION`, `WORLD_UNIQUE` (decides NPC memory) |
| `version`, `license` | text |
| `source` | `original` or `derived` |
| `period` | optional; a period id on this NPC's card (e.g. `period: later`). At most one persona per NPC per period; requires a base persona of the same `tier`. Other periods use the base unless they have their own. |
| Body size | at most 256 KiB before `<!-- -->` comments are removed, at most 24 KiB (UTF-8) after |
| Body content | prose: not empty, no ` ``` ` or `~~~` anywhere, no line starting with `=====`, no line starting with an engine section marker (nor with another form of either: full-width `＝`, vertical `︻`, one under a combining mark, spaces put into a marker) |
| `## 測試錨點` | optional section, exactly that heading, at most once; one table `類型｜試探｜通過的反應` |

The engine section markers a body line may not start with are, exactly: `【引擎`, `【引擎狀態】`, `【可登場 NPC】`,
`【任務】`, `【目前可成立的旗標`, `【開場`, `【本區地點】`, `【相關地點`, `【別的區域`, `【已離場`, `【沒有寫到的地方`, `【人格檔案`, `【上一回合結果`, `【玩家角色`, `【玩家行動】`,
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
| `until_flags` | list of flag names or `<zone_id>/<flag>` references: once any of them is set the quest is over |
| `during` | list of events of the zone, or stages of them (`<event>/<stage>`): the quest is there only while one of them is on ([living-world.md](living-world.md#an-event-with-stages-eventsyaml)) |
| `afterwards` | a flag of the quest -> one line, 300 characters at most: what is still to be seen in the turn after the one that set it ([living-world.md](living-world.md#after-a-quest-is-done-afterwards)) |
| `flag_rules` | mapping: flag name -> rule |

A quest that is over is told no model and is on no opening card, and none of its flags can be set any more; one of its
own flags may be what ends it. (A flag that another quest declares too goes on while that one does.)

**World flags** are declared in two ways: a line of the body that contains `world_flag.<name> = true` (only that
positive form counts), or a key of `flag_rules`. Every quest must declare at least one flag. A flag is a name
(`[A-Za-z][A-Za-z0-9_\-]{0,63}`).

**Flag rules** (optional; without a rule a declared flag can be set at any time the planner judges the player's action
to have earned it, once its quest is open: while the quest waits for a flag, or its title names an NPC who may not appear
yet, only a flag with a `trigger` can be set. Write a `trigger` for each):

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
| `requires_flags` | every one of these is already set (a bare name is a flag of this zone; `<zone_id>/<flag>` is a shared flag from the save's shared list) |
| `requires_any_flags` | one at least of these is already set, beside all of `requires_flags`: two references or more, each once, written as there (for one flag write `requires_flags`). For what comes after any of several ends of a story, which `excludes_flags` keeps apart |
| `excludes_flags` | none of these is set; the pair excludes each other both ways, for the pair listed only |
| `phases` | one of these phase ids (of any cycle) is active now; empty or absent means any time |
| `npc_present` | each of these NPCs may appear now **and** is in this turn's validated cast |
| `trigger` | text the planner reads to decide whether the player's action earns the flag; the engine never interprets it. A rule without one says nothing of what brings its flag about: until a quest that declares it is told of (a flag among its `prerequisites` does not hold, or its title names an NPC who does not appear yet), the flag is not offered and is refused. A quest that would wait for its own flag that way fails validation: give the rule a `trigger` **Write one for every flag**: without it the planner judges by the flag's name and the first 900 characters of the quest. `seed audit` lists each flag that has none (`suggestion:`), with the line of the quest's text that has the flag, as it is written, to make one of; no model is given that line. **Do not name in it an NPC who may not appear yet**: no model is told the trigger until they do, and the planner has the flag's name alone (write `找到失蹤的船工`, not the name). `seed audit` lists those too (`suggestion:`) |
| `scope` | optional: `player` (the default) or `world`. In a shared world (RFC-0003) a `world` flag, once it holds, holds for every player in that zone, and a `player` flag only for the player who earned it; a single-player game reads both alike. Scope and sharing are two dimensions (RFC-0002 §2.2): a shared flag (the manifest's `shared_flags`) has the scope its owner zone's rule gives it, `player` when it says none. A `player` shared flag is the cross-zone progress of the player who established it (that player reads `<zone_id>/<flag>` in every zone, no other player does); a `world` one is every player's. The two ends of an `excludes_flags` pair must be of one scope: a `world` flag and a `player` flag (a shared `<zone_id>/<flag>` has its owner's scope) that exclude each other fail `seed audit --strict`. In a shared world `excludes_flags` is checked within one layer: a `world` flag against the zone's `world` flags and the world-scope shared flags, a `player` flag against its player's own `player` flags and player-scope shared flags. The world layer is one layer across zones: when a zone's `world` flag excludes a world-scope shared `<zone_id>/<flag>`, the owner zone refuses that shared flag while the other holds too, so the second of the two is refused in either order. `requires_flags` may name a flag of either scope. A `world` flag's id is public (RFC-0003 §2.3): it may not hold the id, name or an alias of an NPC whose `appears_when` names a `player` flag (`seed audit --strict`) |

`zones`, which World #001's RFC-0002 proposal also listed, is not a rule key here, because a quest's
rules apply in its own zone.

A rule must be a mapping (an unconditional rule is `{}`), and one flag's rule may be defined in one quest only (other
quests may still declare the same flag with `world_flag.<name> = true`). In planner mode the number of NPCs the plan
may put on stage is the largest `npc_present` list of the zone, and at least 3; without a planner (`--no-plan`) the
cast is every NPC who may appear now, with no such cap. `templates/quest.md` shows `flag_rules` as a commented-out,
optional block.

## Rules across files

- `zone_id`: when `README.md` or any quest states one, `environment.yaml` must state one too, and they must be equal.
- Every flag a rule's `requires_flags`/`requires_any_flags`/`excludes_flags` names with a bare name must be declared in this zone, and a
  `<zone_id>/<flag>` entry must be a shared flag that `world-pack.yaml` lists with that zone as owner (an unlisted flag or
  another owner is an error); a rule may not name itself; a flag may not be both required and excluded by one rule, nor
  may one of `requires_any_flags` be in either of the other two lists.
  An `appears_when` may name a flag of this zone, or another zone's shared flag as `<zone_id>/<flag>` (the same rules as
  a flag rule's reference; in a shared world judged by what this turn's player sees, RFC-0003 §2.5).
- `seed audit --strict` (over a whole pack) also checks that a qualified reference's zone exists, that the owner zone
  really declares the shared flag, and that a zone declares no shared flag owned by another zone; that no two zones
  state one `zone_id` (whether anything names it or not); and, in a pack that uses `shared_flags` or any
  `<zone_id>/<flag>` reference, that every zone states a `zone_id`; that the main cycles of a pack that declares
  `shared_flags` are of one length (the minutes of the first of `cycles`; 1,440 in a zone that declares none: phases,
  other cycles and weather may differ), which a shared world asks of every pack; and that the `requires_flags` of all the zones, joined into one graph (`<zone_id>/<flag>` nodes; `npc_present` counts as the NPCs' `appears_when` flags),
  hold no loop across zones (nor by what a flag without a `trigger` waits for; of a pack without `shared_flags` that is a
  warning, and an error once the pack is loaded whole).
- A pack that declares `shared_flags` is played whole or not at all: when one zone does not validate, or a check above
  fails, no zone of it is begun or resumed. In a pack without `shared_flags` each zone stands alone. Keep only the pack
  in its directory: another world pack below it (a `world-pack.yaml` with zones of its own), or a link of any kind (a
  Python `.venv` holds one), fails `seed audit --strict` and stops such a pack from being played.
- Every phase in `phases` must be a phase id of this zone; every NPC in `npc_present` an `npc_id` of this zone.
- Prerequisites may not loop, counting `npc_present` as "needs that NPC's `appears_when` flags".
- Whatever `until_flags` ends must not be over before it begins: an NPC whose `requires_flags` hold only once an end of
  theirs does, and a flag that needs one while its quest, or an NPC in its `npc_present`, ends with it, are errors
  (followed all the way, from zone to zone too). An end that may come before a flag something else still waits for, and
  does not need that flag, is a warning: a player who comes to the end first can never go on there.
- A rule whose prerequisites include two mutually exclusive flags, and an NPC whose `appears_when` needs both of a pair,
  are errors: flags are monotonic and a pair excludes both ways, so such a flag never unlocks and such an NPC never
  appears. The prerequisites are followed all the way, through `npc_present` too, and the flag itself counts (a flag
  that needs what it excludes). For a pair of two `player` flags, what a `scope: world` flag met on the way needs does
  not count (in a shared world another player may have established it); the flag looked at counts its own
  prerequisites, whatever its scope. (Looked for only when there is no loop.) The two ends of an
  exclusive pair must be of one scope (two `scope: world` flags, or two player flags; a `<zone_id>/<flag>` reference has
  its owner's scope): a pair of two scopes is a `seed audit --strict` error, in one zone or across zones (RFC-0003
  §2.5). `seed audit` over a pack, and `zones_of_pack`, follow the prerequisites from zone to zone and look for the pairs of
  every zone: such a rule or NPC is an error of the pack, `zones/<zone_id>: …`.
- With `requires_any_flags` one way is enough: a flag or an NPC is an error only when every way to it is shut, whatever
  shuts each (both flags of an exclusive pair, the flag itself first, an end that `until_flags` names), found by following
  the ways as far as they go, from zone to zone too. Of a flag with more than 64 ways only what all of them share is
  known: then an end that is dead in each for a reason of its own may not be found, and nothing false is said. Two quests
  each of which ends the other are not taken for an exclusive pair, and an event that is over before a flag can be set
  (`during`) is not looked for.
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
