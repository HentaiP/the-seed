# Validation errors: what they say, what they mean, how to fix them

The strict loader (`theseed.pack`) lists **every** problem of a zone and runs nothing until the list is empty.
`seed validate`, `seed audit`, `seed play`, `seed preview`, `seed probe` and the MCP tools `validate_zone`,
`validate_zone_files` and `audit_pack` all print the same messages, because they run the same code.
The messages of `foes.json` are in [fights.md](fights.md).

How to read this page:

- Messages with concrete names (`npcs/npc-a.md`, `'theme'`) are copied from real runs against a deliberately broken
  pack. Messages with `<placeholders>` are the code's message templates; the code fills in what the placeholder names.
- `sdk/python/tests/test_skill_docs.py` checks every message in the first column of every table below against the
  strings of the SDK's source: none is invented.
- The prefix says where: `world-pack.yaml`, `README.md`, `environment.yaml`, `npcs/<file>`, `personas/<file>`,
  `quests/<file>`; a dotted suffix names the field (`npcs/npc-a.md.npc_id`). Cross-file problems name what they
  connect (`flag_rules.<flag>`, `identity '<name>'`).
- Fix them all, then run `seed validate` again. A file that fails early is not checked any further, so new errors can
  appear once old ones are gone, and a parse error can cause follow-on errors elsewhere (for example a broken
  `environment.yaml` has no phases, so every `daily_routine` key is reported as unknown).

What a failing run looks like (exit 2 for `seed validate`; `seed audit --strict` exits 1):

```text
$ seed validate broken-pack/zones/zone-003 --pack-root broken-pack
zone does not match the Seed formats:
  - world-pack.yaml: unknown key 'theme'
  - world-pack.yaml: ruleset.magic_system is required (none / elemental / tactical_tech / custom)
  - personas/npc-d.md.tier: invalid value 'HERO'
  - personas/npc-d.md: license is required
  - personas/npc-d.md: the body must be prose (code fences are refused)
  - personas/npc-d.md: a body line may not open an engine section (found '【玩家行動】')
  - personas/npc-d.md: 測試錨點 header must be 類型｜試探｜通過的反應
```

The `world-pack.yaml` lines repeat in every zone of an audit: the manifest is parsed once and its errors are reported
for each zone that uses it.

## The zone path and the trust boundary

These stop the command before the zone is read. `seed validate`, `seed play` and `seed preview` print the message and
exit 1; `seed probe` exits 2; the MCP tools return it as the tool error, with the pack root's path replaced by
`<root>`.

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `zone directory not found: /path/to/pack/zones/zone-404` | the zone directory does not exist below the pack root | check the path; it is resolved from the working directory |
| `zone /path/to/zone is outside the trusted pack root /path/to/pack (use --pack-root)` | the zone is not inside `--pack-root` (default: the working directory) | pass `--pack-root` as the pack's root directory |
| `zone path must not use '..' below the pack root: broken-pack/zones/../zones/zone-009` | a `..` segment below the pack root | write the plain path |
| `zone path contains a symlinked directory below the pack root: <path>` | a directory between the pack root and the zone is a link | use the real directory as `--pack-root`, or a path without the link |
| `zone path must be a plain path below the pack root: <path>` | (library: `validate_zone(root, rel)`) `rel` is not a `/`-separated plain path | pass `zones/<zone>` |
| `pack root <path> cannot be opened (<reason>)` | (library) the pack root itself cannot be opened | check the directory |

## Files that cannot be read

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `world-pack.yaml: not found between the zone and the pack root` | no manifest in the zone or any directory above it up to the pack root | add `world-pack.yaml` at the pack root (copy `templates/world-pack.yaml`) |
| `world-pack.yaml: must be a regular file` | the nearest entry named `world-pack.yaml` is a directory or another kind of entry | make it a file |
| `world-pack.yaml: symlinks are refused` | the manifest is a symbolic link | copy the file instead of linking it |
| `environment.yaml: missing, or not a regular file inside the pack root` | the zone has no `environment.yaml` (or it is a link or a directory) | add one; it is what makes a directory a zone |
| `README.md: must be a regular file inside the pack root (symlinks are refused)` | `README.md` is a link or not a file | replace it with a regular file |
| `npcs/link.md: must be a regular file inside the pack root (symlinks are refused)` | an entry of `npcs/`, `personas/` or `quests/` is a link | copy the file into the zone |
| `<folder>/: must be a real directory inside the pack root (symlinks are refused)` | `npcs/`, `personas/` or `quests/` is a link or a file | make it a real directory |
| `<folder>/: cannot be listed (<reason>)` | the operating system refused to list it | fix the permissions |
| `<folder>/<file>: cannot be inspected (<reason>)` | the operating system refused to look at the entry | fix the permissions |
| `<file>: cannot be read (symlinks are refused)` | a link was found on the way while reading | remove the link |
| `<file>: cannot be read (<reason>)` | the read failed (the reason is the system's own wording, for example `Permission denied`) | fix the permissions |
| `<file>: is larger than 1024 KiB` | a file over 1 MiB is refused unread | split or shorten it |
| `<file>: is not valid UTF-8` | the bytes are not UTF-8 | save it as UTF-8 |

On Windows every reparse point is refused and reported like a link (`symlinks are refused`): OneDrive "files
on demand" placeholders and deduplicated files included. Keep packs (and saves) outside folders OneDrive manages.

## YAML that does not parse

The loader wraps the YAML problem in the file's message. The parser's own position text follows, collapsed to one
line and cut at 140 characters, so a message can end mid-word.

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `environment.yaml: does not parse (duplicate key 'temperature_c' in "<unicode string>", line 4, column 3: temperature_c: 19 ^)` | a key appears twice in one mapping | keep one |
| `environment.yaml: does not parse (YAML anchors (&name) are not allowed in Seed files in "<unicode string>", line 3, column 13: atmosphere: &a ^)` | an anchor `&name` | write the value out |
| `quests/q-h.md: frontmatter does not parse (YAML aliases (*name) are not allowed in Seed files in "<unicode string>", line 4, column 16: prerequisites: *missing ^)` | an alias `*name` | write the value out |
| `quests/q-e.md: frontmatter does not parse (YAML tag 'tag:yaml.org,2002:timestamp' is not accepted here (explicit tags allowed: !!str !!int !!float !!bool !!null !!seq !!map) in "<unic)` | an explicit tag outside the allowed seven | drop the tag: dates stay strings anyway |
| `npcs/<file>: yaml does not parse (<parser message>)` | the card's ` ```yaml ` block is not valid YAML | fix the block |
| `<file>: does not parse (<parser message>)` | `world-pack.yaml` or `environment.yaml` is not valid YAML | fix the syntax at the line and column given |
| `<file>: frontmatter does not parse (<parser message>)` | the frontmatter of `README.md`, a quest or a persona is not valid YAML | fix it |

The parser messages the Seed loader adds itself, inside the parentheses:

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `duplicate key <key>` | a repeated key | keep one |
| `YAML anchors (&name) are not allowed in Seed files` | an anchor | write values out |
| `YAML aliases (*name) are not allowed in Seed files` | an alias | write values out |
| `YAML tag <tag> is not accepted here (explicit tags allowed: !!str !!int !!float !!bool !!null !!seq !!map)` | a tag outside the list | remove it |
| `the value is not valid for its explicit tag <tag>` | for example `!!int five` | fix the value or drop the tag |
| `a number is longer than 64 characters` | a number literal over 64 characters | shorten it |
| `YAML nesting is deeper than 64 levels` | more than 64 levels | flatten the structure |
| `YAML document has more than 50000 nodes` | one document over 50,000 nodes | split the content |
| `nesting is too deep` | the parser itself ran out of depth | flatten the structure |
| `the document cannot be constructed (<exception class>)` | a value could not be built | simplify the value |
| `an escape produced text that is not valid Unicode (an unpaired surrogate)` | an escape such as `"\ud800"` | remove it |
| `a YAML escape produces invisible format characters (U+200B); zero-width, bidi and similar characters are refused` | (NPC cards and personas) an escape such as `"\u200b"` spells a refused character | remove it |

## Unknown keys and wrong value types

Every mapping with a spec reports unknown keys and wrong types the same way.

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `world-pack.yaml: unknown key 'theme'` | a key that is not in the format | remove it, or check its spelling against [world-pack-format.md](world-pack-format.md) |
| `README.md: unknown key 'mood'` | the same, in a frontmatter | remove it |
| `<where>: <count> more unknown keys are not listed` | more than 10 unknown keys in one mapping: the rest are counted | remove them all |
| `<where>: unknown keys [<keys>]` | unknown keys in a phase or a flag rule, listed together | remove them |
| `environment.yaml.atmosphere.temperature_c: invalid value 'warm'` | the value has the wrong type (a number is expected) | use the type of the field's row in [world-pack-format.md](world-pack-format.md) |
| `npcs/npc-a.md.npc_id: invalid value 'npc a'` | an id that is not a name (`[A-Za-z][A-Za-z0-9_\-]{0,63}`, exactly as written) | use letters, digits, `_` and `-`, starting with a letter |
| `quests/q-a.md.type: invalid value 'side_quest'` | a value outside an enumeration | use one of the listed values (`side_story`) |
| `personas/npc-d.md.tier: invalid value 'HERO'` | a tier outside the five | `AMBIENT`, `VENDOR`, `QUEST_GIVER`, `COMPANION` or `WORLD_UNIQUE` |
| `<where>.<key>: must be a mapping` | a nested section (`ruleset`, `atmosphere`, ...) is not a mapping | write it as a mapping |

## `world-pack.yaml`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `world-pack.yaml: ruleset.magic_system is required (none / elemental / tactical_tech / custom)` | the one required field is missing | add `ruleset: {magic_system: "none"}` (or another of the four) |
| `world-pack.yaml shared_flags: must be a mapping of flag name -> {owner: zone_id}` | `shared_flags` is a list or a scalar | map flag names to `{owner: <zone_id>}` |
| `world-pack.yaml shared_flags: invalid flag name 'bad name'` | a shared flag name that is not a name | rename the flag (`[A-Za-z][A-Za-z0-9_\-]{0,63}`) |
| `world-pack.yaml shared_flags.relic_found: must be {owner: <zone_id>}` | a shared flag whose value is not exactly `{owner: ...}` | write `relic_found: {owner: "zone-a"}` |
| `world-pack.yaml shared_flags.relic_found.owner: must be a zone id (text without /)` | an owner that is not text, is empty, or holds `/` | give the zone's id |
| `<file>: must be a mapping` | the document is not a mapping (also `environment.yaml`) | write keys at the top level |

## `environment.yaml` and cycles

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `environment.yaml: hearing.layers is required` | one of the four required fields is missing (`atmosphere.temperature_c`, `hearing.layers`, `touch.ground_materials`, `smell.primary_notes`) | add it |
| `environment.yaml: smell.primary_notes is required` | the same | add it |
| `<where>: cycles must be a non-empty list` | `cycles:` is not a list of cycles | list at least one cycle, or remove `cycles` for the default day |
| `<where>: cycles[<n>] must be a mapping with a unique id` | a cycle without a name id, or a repeated id | give every cycle its own `id` |
| `<where>: phases must be a non-empty list` | a cycle without phases | add phases |
| `<where>[<n>]: must be a mapping` | a phase is not a mapping | write `{id: ..., duration_min: ..., temp_c_range: [...]}` |
| `<where>[<n>]: id must be a unique name` | a phase id is missing, not a name, or repeated in the cycle | fix the id |
| `<where>[<n>]: duration_min must be a positive integer` | `duration_min` is not an integer >= 1 | fix it |
| `<where>[<n>]: temp_c_range must be [start, end] numbers` | not two numbers | write `[start, end]` |
| `<where>[<n>]: name/note must be text` | `name` or `note` is empty or not text | fix or remove them |
| `<where>: phase ids <ids> are already used by another cycle (ids are zone-wide)` | two cycles share a phase id | rename one |

## Zone `README.md`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<where>: frontmatter is not terminated` | an opening `---` without a closing `---` line (README, quest or persona) | close the frontmatter |
| `<where>: frontmatter is larger than 64 KiB` | the frontmatter of a README or a quest is over 64 KiB | shorten it |
| `<where>: frontmatter must be a mapping` | the frontmatter is a list or a scalar | write keys |
| `world-pack.yaml newcomer: must be {carries: [lines]}` | another key, or a list alone | write `newcomer: {carries: ["…"]}` |
| `world-pack.yaml newcomer.carries: must be a list of 1 to 5 lines` | none, too many, or one text | keep what matters in the first minutes |
| `world-pack.yaml newcomer.carries[0] must be one line of 1 to 40 characters that does not begin with a section marker (【 or =====)` | it is empty, too long or of several lines | shorten it |
| `world-pack.yaml newcomer.carries: it counts things, and the pack has no items.yaml beside it; write lines alone` | the counted form needs [`items.yaml`](trades.md) | write lines, or the file |
| `world-pack.yaml newcomer.carries speaks of '小芮' (zones/zone-001/npcs/npc-g.md), who is not always there (appears_when): everybody has these things from the first turn; leave them out of it` | everybody would read that name | leave the name out |
| `README.md: opening_quests: 'quest-x' is not the quest_id of a quest of this zone` | the list names another quest, or a file | write the `quest_id` of a quest of this zone |
| `README.md: near: 'zone-001' is this zone itself` | a zone is not beside itself | leave it out |
| `zones/zone-001/README.md: near: 'zone-009' is not a zone of this world pack; nobody is told of it` | a warning: the id is not one of the pack's (or the pack is a part of a larger one) | write an id the pack has |
| `README.md: zone_id 'zone-01' does not match environment.yaml 'zone-001'` | the two state different zone ids | make them equal |
| `environment.yaml: zone_id is required when README.md or a quest declares a zone_id` | a README or quest states `zone_id` and `environment.yaml` does not | add `zone_id` to `environment.yaml` |

## `npcs/*.md`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| ````npcs/npc-i.md: NPC cards take no frontmatter; put everything in the single ```yaml block```` | the card starts with `---` | move every key into the yaml block |
| ````npcs/npc-e.md: must contain exactly one ```yaml block and no other code fences```` | zero, two or more code fences | keep one ```` ```yaml ```` block |
| `<where>: yaml block must be a mapping` | the block is not a mapping | write keys |
| `npcs/npc-a.md: npc_id 'player' is what the engine calls whoever plays (their words, as the NPCs remember them): give the NPC another id` | an NPC card, or its folder of memories, would be the player's | give the NPC another id |
| `<where>: npc_id is required` | `npc_id` or `name` is missing | add it |
| `<where>: appears_when must be {requires_flags: [flag names or <zone_id>/<flag> references], until_flags: [the same]}, either or both, and with until_flags afterwards: a line of text` | another key, or entries that are neither flag names nor `<zone_id>/<flag>` | write `appears_when: {requires_flags: [...], until_flags: [...]}` |
| `<where>: appears_when.requires_any_flags must be a list of two or more flag names or <zone_id>/<flag> references, each once (for one flag write requires_flags)` | one flag, none, one twice, or an entry that is no flag name | list the flags one of which will do; for one flag write `requires_flags` |
| `npcs/npc-g.md: appears_when: requires_flags has a flag of requires_any_flags already, so that list asks for nothing: leave it out of one` | that flag has to hold in any case, so the choice is none | take it out of the list it is not meant for |
| `<where>: appears_when.afterwards is what is said once until_flags ended it: there are none` | `afterwards` without `until_flags` | add the flags that end it, or remove the line |
| `<where>: appears_when.afterwards must be one line of 1 to 120 characters that does not begin with a section marker (【 or =====)` | it is empty, too long, broken over lines or no text | write one short sentence |
| `<where>: persona must be a mapping` | `persona` is missing or not a mapping | add the `persona:` section |
| `<where>: persona.speech_style is required` | no speech style | add one |
| `npcs/npc-a.md: persona.knowledge_scope must have non-empty knows and does_not_know lists` | both lists are needed, each with at least one item | add the missing list |
| `<where>: persona.daily_routine must map phase ids to text` | empty, or a value that is not text | map phase ids to what the NPC does |
| `npcs/npc-j.md: daily_routine keys ['dusk', 'noon'] are not phases of this zone` | routine keys that are not phase ids (the default ones are `morning`, `afternoon`, `evening`, `night`) | use the zone's phase ids |
| `npcs/npc-f.md: contains invisible format characters (U+200B); zero-width, bidi and similar characters are refused` | an invisible format character anywhere in the file (U+200C and U+200D are allowed) | delete it; editors and copy-paste insert them silently |
| `identity '阿紅' is used by both npc-b.md and npc-c.md` | two NPCs share an `npc_id`, `name` or alias, as a reader sees them | rename one |
| `the names 'Ann' (npcs/npc-b.md) and 'ANN' (npcs/npc-c.md) are one name once folded (full-width letters, case, marks and invisible characters set aside): the names of a zone's NPCs must differ` | two display names differ only in ways a player would not tell apart | rename one |
| `zones/zone-a/npcs/npc-b.md: publicly_known: NPC 'npc-b' appears to some players alone (its appears_when names the player-scope flag 'met_her'): not everyone knows of them` | a `publicly_known` NPC waits for a personal flag; reported under `## ✗ shared flags` | drop the mark, or let a `scope: world` flag decide |
| `zones/zone-a/npcs/npc-b.md: publicly_known: the name '找白狼的旅人' holds '白狼' of NPC 'npc-wolf' (zones/zone-b/npcs/npc-wolf.md), who has a condition for appearing: the list would name them before that holds` | a public name gives away someone who is not there yet | rename the public NPC, or drop the mark |
| `zones/zone-a/npcs/npc-b.md: publicly_known: the name '老樂師的徒弟' holds '老樂師' of NPC 'npc-musician' (zones/zone-a/npcs/npc-musician.md), who is not marked publicly_known: the list would name them to a player who has not met them` | a public name gives away someone of the same zone the player has not met | mark that NPC too, rename the public one, or drop the mark |
| `zones/zone-a/npcs/npc-b.md: publicly_known: NPC 'npc-b' has a condition for appearing in another zone (zones/zone-b/npcs/npc-b.md): the list would say they are about before that holds` | the same NPC waits for a flag elsewhere | drop the mark, or the condition |
| `zones/zone-a/npcs/npc-b.md: the name '找白狼的旅人' holds '白狼' of NPC 'npc-wolf' (zones/zone-b/npcs/npc-wolf.md), who has a condition for appearing that this NPC does not wait for: a player would read that name before it holds` | a card, marked or not, whose name gives away someone who is not there yet; an error of `seed audit --strict` (under `## ✗ shared flags`), a warning where the pack is being run (under `## ⚠ names of NPCs`, and in the server's log) | rename this NPC, or give it the same `appears_when` |
| `npcs/npc-b.md: appears_when flag 'door_open' is not declared in this zone` | the NPC waits for a flag no quest declares | declare the flag in a quest, or fix the name |
| `npcs/npc-stone-keeper.md: appears_when: 'zone-a/relic_shown' is not a shared flag (shared_flags does not list 'relic_shown')` | an `appears_when` reference to another zone's flag the manifest does not share (the other messages of a flag rule's reference apply too; across zones, under `## ✗ shared flags`, `zones/<zone_id>/npcs/<file>: appears_when: zone 'zone-x' is not a zone of this world pack (referenced 'zone-x/relic_found')`) | list the flag in `shared_flags` with its owner, or fix the reference |

## `personas/*.md`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<where>: personas need frontmatter (templates/persona.md)` | no frontmatter | start from `templates/persona.md` |
| `<where>: frontmatter is larger than 4 KiB` | the persona frontmatter is over 4 KiB | keep only the six required keys and optional `period` |
| `personas/npc-d.md: license is required` | one of the six required keys is missing (`persona_id`, `npc_id`, `tier`, `version`, `source`, `license`) | add it |
| `<where>: npc_id 'npc-x' is not an NPC of this zone` | the persona's `npc_id` names no NPC card | use the card's exact `npc_id` |
| `<where>: npc_id <id> already has a persona (<file>)` | two base personas for one NPC | merge them or specify the matching `period` on the replacement |
| `persona_id <id> is used by both <file> and <file>` | a repeated `persona_id` | rename one |
| `<where>: body is larger than 256 KiB before HTML comments are stripped` | the raw body is over 256 KiB | shorten it |
| `<where>: HTML comment is not terminated` | a `<!--` without `-->` | close the comment |
| `<where>: body is larger than 24 KiB (UTF-8)` | over 24 KiB once comments are removed | shorten it: this text goes into every writer request that carries it |
| `personas/npc-d.md: the body must be prose (code fences are refused)` | ` ``` ` or `~~~` anywhere, even inside a quote or a list | rewrite it as prose |
| `<where>: a body line may not start with '=====' (that delimiter belongs to the persona block)` | a line that could close the engine's persona block (full-width `＝＝＝＝＝`, or one under a combining mark, is the same line to a reader) | reword the line |
| `personas/npc-d.md: a body line may not open an engine section (found '【玩家行動】')` | a line that starts like an engine section | reword the line |
| `<where>: the body is empty` | nothing visible is left once comments and the anchor section are removed | write the persona |

The `測試錨點` (test anchor) section:

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| ``<where>: the section heading must be exactly `## 測試錨點` `` | a near miss (`### 測試錨點`, `## 測試錨點：`, extra spaces) | write exactly `## 測試錨點` |
| `<where>: 測試錨點 may appear only once (found 2 headings)` | two headings that mention 測試錨點 | keep one |
| `<where>: 測試錨點 must hold a markdown table` | the section has no table | add the table, or remove the heading |
| `<where>: 測試錨點 must be a markdown table (every row starts and ends with \|; found <line>)` | a table-like line that does not start with `\|` | start and end every row with `\|` |
| `<where>: 測試錨點 must be a markdown table (every row starts and ends with \|)` | a row that starts with `\|` but does not end with one | end it with `\|` |
| `<where>: 測試錨點 rows may not contain an escaped pipe (a backslash before \|): write the character another way (the full-width ｜ is fine)` | a backslash and pipe in a row | use `｜` inside cells |
| `<where>: 測試錨點 must hold exactly one markdown table` | a second table after other lines | keep one table |
| `<where>: 測試錨點 has a line that looks like a table row but is not part of the table (every row starts and ends with \|; found <line>)` | a line with `\|` or `｜` outside the table | remove the bar or make it a row |
| `personas/npc-d.md: 測試錨點 header must be 類型｜試探｜通過的反應` | the header row is not exactly those three columns | write `\| 類型 \| 試探 \| 通過的反應 \|` |
| `<where>: 測試錨點 needs a separator row right after the header (\| :--- \| :--- \| :--- \|)` | no separator row | add it |
| `<where>: 測試錨點 separator row must have exactly 3 columns` | the separator has another number of cells | three cells |
| `<where>: 測試錨點 needs at least one data row` | header and separator only | add a row |
| `<where>: 測試錨點 row <n> must have exactly 3 columns` | a data row with another number of cells | three cells |
| `<where>: 測試錨點 row <n> repeats the header or the separator row (a second table right after the first one?)` | a second header inside the table | remove it |
| `<where>: 測試錨點 row <n> has an empty cell` | a cell with nothing visible | fill it |
| `<where>: 測試錨點 row <n> has an empty 試探 (nothing is left once 「」 are removed)` | the probe text is only brackets | write the question |

## `quests/*.md` and flag rules

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<where>: quests need frontmatter (templates/quest.md)` | no frontmatter | start from `templates/quest.md` |
| `quests/q-g.md: declares no world flags` | no `world_flag.<name> = true` line and no `flag_rules` key | declare at least one flag |
| `<where>: flag_rules must be a mapping of flag name -> rule` | `flag_rules` is a list or a scalar | map flag names to rules |
| `<where> flag_rules: invalid flag name <name>` | a rule key that is not a name | rename the flag |
| `quests/q-b.md flag_rules.plain: must be a mapping (write {} for an unconditional rule)` | a rule that is not a mapping | write `{}` or a mapping of rule keys |
| `<where> flag_rules.<flag>.<key>: must be a list of names` | `phases` or `npc_present` is not a list of names | fix the list |
| `<where> flag_rules.<flag>.<key>: must be a list of flag names or <zone_id>/<flag> references` | `requires_flags` or `excludes_flags` has an entry that is neither a flag name nor `<zone>/<flag>` | fix the list |
| `<where> flag_rules.<flag>.requires_any_flags: must be a list of two or more flag names or <zone_id>/<flag> references, each once (for one flag write requires_flags)` | one flag, none, one twice, or an entry that is no flag name | list the flags one of which will do; for one flag write `requires_flags` |
| `flag_rules.harbor_bell_rung.excludes_flags: 'lantern_lit' is scope player and 'harbor_bell_rung' scope world: the two ends of an exclusive pair must be of one scope` | an `excludes_flags` pair of a `world` flag and a `player` flag (RFC-0003 §2.5); across zones the same message, under `## ✗ shared flags` and after `zones/<zone_id>/quests/<file>: `, judges a `<zone_id>/<flag>` by its owner zone's `scope` | give both ends one scope, or express the change with a new flag of the same scope |
| `<where> flag_rules.<flag>.trigger: must be text` | an empty or non-text trigger | write the condition |
| `flag_rules.door_open.requires_flags: 'ghost_flag' is not declared in this zone` | a required or excluded flag no quest declares | declare it, or fix the name |
| `flag_rules.door_open.requires_flags: 'zone-a/ghost_flag' is not a shared flag (shared_flags does not list 'ghost_flag')` | a qualified reference to a flag `world-pack.yaml` does not list under `shared_flags` | list it in `shared_flags`, or use a flag of this zone by name |
| `flag_rules.door_open.requires_flags: 'zone-b/ghost_flag' names this zone; write a flag of this zone by its name, not as a qualified reference` | a qualified reference to the zone it stands in | write the bare flag name |
| `flag 'relic_found' is a shared flag of 'zone-a': this zone may not declare it` | a non-owner zone declaring a shared flag's name | let the owner zone declare it; read it as `zone-a/relic_found` |
| `flag_rules.lights_on.requires_flags: refers to itself` | a rule that requires or excludes its own flag | remove it |
| `flag_rules.torn: a flag cannot be both required and excluded` | the same flag in both lists | keep one |
| `flag_rules.torn: requires_flags has a flag of requires_any_flags already, so that list asks for nothing: leave it out of one` | that flag has to hold in any case, so the choice is none | take it out of the list it is not meant for |
| `flag_rules.torn: a flag of requires_any_flags is excluded too, so it is no way to this one: leave it out` | the rule asks for one of several flags and excludes one of them | keep it in one of the two lists |
| `flag_rules.door_open.phases: 'noon' is not a phase of this zone` | a phase id the zone does not have | use the zone's phase ids |
| `flag_rules.door_open.npc_present: 'npc-z' is not an NPC of this zone` | an NPC id the zone does not have | use an `npc_id` of the zone |
| `flag_rules.<flag>: defined in both <file> and <file>` | two quests define a rule for the same flag | keep the rule in one quest |
| `circular flag prerequisites (via requires_flags / appears_when of npc_present): door_open → key_found → door_open` | the prerequisites loop (an `npc_present` NPC's `appears_when` counts). Of a flag without a `trigger`, what its quest waits for before it is told of counts too, and the message then says so (`a flag without a trigger also needs what its quest waits for …`) | break the loop, or give the rule a `trigger` |
| `flag_rules.open: can never be set: it has no trigger, so it waits until a quest that declares it is told of, and each of them waits (prerequisites, requires_flags, an NPC its title names) for a flag that needs it first` | several quests declare the flag, and none of them can ever be told of | give the rule a `trigger`, or let one of the quests wait for nothing |
| `flag_rules.open: can never be set: it has no trigger, so it waits until a quest that declares it is told of, and what each of them waits for includes mutually exclusive flags` | the same, each quest by a pair of its own that excludes each other; with `, or a flag that needs it first` at the end, some by a pair and some by a flag that comes after | give the rule a `trigger`, or change what one of the quests waits for |
| `quests/<file>: zone_id <id> does not match environment.yaml <id>` | a quest states another zone id | make them equal |

### Prerequisites that exclude each other

An error, in one zone and across zones (RFC-0002 §2.5). Flags are monotonic (nothing is ever withdrawn) and a pair
excludes both ways, so a flag or an NPC whose prerequisites include both ends of a pair can never be reached. The
prerequisites are followed all the way (`requires_flags`, and the `appears_when` of the NPCs in `npc_present`), and the
flag itself counts. For a pair of two `player` flags, what a `scope: world` flag met on the way needs does not count: in
a shared world another player may have established it (RFC-0003 §2.5). A pair of two `world` flags counts everything.

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `flag_rules.both_ends: prerequisites include mutually exclusive flags 'ends_bad' and 'ends_good' (it can never unlock)` | the flag needs both of an excluded pair, counting its prerequisites' own | change its requirements or the exclusion |
| `npcs/npc-g.md: appears_when: until_flags 'door_open' holds as soon as its requires_flags do (the NPC can never appear)` | what the NPC waits for needs the very flag that ends it | swap the two, or end it with a later flag |
| `flag_rules.key_found: needs 'door_open', and once that holds quests/quest-key.md is over (it can never be established)` | the rule's own quest, or an NPC of its `npc_present`, ends with a flag the rule needs | end it with a later flag, or drop the need |
| `flag_rules.key_found: once what it needs holds, every quest that declares it is over (it can never be established)` | more than one quest declares the flag, and each of them ends with a flag it needs | let one of them go on, or drop the need |
| `flag_rules.epilogue: can never be set: whichever flags of requires_any_flags hold, what it needs includes mutually exclusive flags, this flag itself first, or what ends its quest or somebody it needs on stage` | every way to the flag is shut, each perhaps by something else; the choice may be in the rule of a flag it needs. Only the flag at which the ways end is named, not those that wait for it | open one of the ways: change what one of the flags of the list needs or excludes, or what this rule needs beside it |
| `npcs/npc-g.md: appears_when: whichever flag of requires_any_flags holds, what the NPC waits for includes mutually exclusive flags (the NPC can never appear)` | the same of an NPC card | as above |
| `npcs/npc-g.md: appears_when: whichever flag of requires_any_flags holds, one of until_flags holds by then (the NPC can never appear)` | each of the flags the NPC may begin with needs, or is, one that ends them | end them with a later flag, or let one of the list do without it |
| `flag_rules.key_found: once 'door_open' holds quests/quest-key.md is over, though that does not wait for this flag and flag_rules.chest_open does: whoever comes to the end first can never go on there` | a warning: the end may come before a flag that is still waited for | let the end need that flag, or let what waits do without it |
| `README.md: the zone has no opening line: the quotation that begins '河霧<b>每天…' is not used: it has more than text in it (html_inline); an opening is a quotation of plain text, by itself, before the first `## `` | a warning: something in the first quotation is no text or emphasis (the Markdown parser's word for it stands in brackets: `html_inline`, `link`, `bullet_list`, `fence`…), so nobody is told it; the reason may also be an HTML tag before it | write it as plain text |
| `README.md: the zone has no opening line: the first quotation, '歡迎。', comes after a `## ` heading; an opening is a quotation of plain text, by itself, before the first `## `` | a warning: the opening is looked for before the first `## ` alone | move it up |
| `README.md: the fenced block that begins at line 4 is closed by nothing: all to line 7 is left out, with the bullets '橋面', '渡口'` | a warning: the fence takes the rest of the file, or of its list item (lines are counted from the first below the frontmatter) | close it with the same mark |
| `README.md: the fenced block that begins at line 4 holds a `## ` heading: if it was left open, all to line 8 is lost, with the bullets '橋面'` | a warning: the block ends, perhaps at the mark that was to begin the next | close it where it was to end; nothing, when the heading and its bullets are an example |
| `README.md: the comment that begins at line 3 is closed by nothing: what stands after it is told to nobody` | a warning: a reader does not see it either | close it with `-->` |
| `README.md: the bullet at line 3 has HTML beside its name: it is no place, nor is what stands under it told` | a warning: a tag in the first line of a bullet, which may hide what is in it | write it as plain text |
| `README.md: line 5 holds HTML: that paragraph is told to nobody` | a warning: a tag in the text below a place's name | write it as plain text |
| `README.md: line 4 looks like a link definition and is none, in the middle of a paragraph: it is told as it stands; put an empty line before it` | a warning: `[//]: # (a note)` right below a line of text is text, to Markdown and to the engine | an empty line before it, or `<!-- -->` |
| `README.md: the numbered list at line 3 names no places, though it reads like it: '赤沙海', '鐵骨礁'; begin each with `- ` if they are places` | a warning: the items of a numbered list under a map heading begin with a name in bold | write them as bullets if they are places; nothing if they are steps |
| `README.md: what begins at line 3 is HTML to Markdown, up to an empty line, and the bullets in it are no places: '廣場'` | a warning: a line of HTML (or `code (four spaces in)`) takes the lines right below it along | an empty line after the tag; begin the bullets at the margin |
| `README.md: the text at line 3 is a heading, for a line of `---` or `===` stands right below it, and begins a section of its own: the bullets after it are no places: '廣場'; put an empty line between them, or begin the heading with `## `` | a warning: only a heading written `## ` begins a map section, and an underlined one ends it | as it says |
| `README.md: the item at line 4 is further in than the hidden one above it: it is taken for a part of that, and hidden too` | a warning: to Markdown they stand side by side | indent it as far as the text of the hidden item; or no further than its mark, if it is not hidden |
| `README.md: the paragraph at line 6 is further in than the hidden item above it: it is taken for a part of that, and hidden too` | a warning: to Markdown it belongs to the item around the hidden one | indent it as far as the text of the item it belongs to |
| `README.md: longer than 131072 characters: what stands after line 9000 is not read` | a warning: a README is read to that length | shorten it |
| `README.md: the place '舊倉' speaks of what is not open yet ('解鎖'): a place's text is told to the models whatever flags hold; leave it out, or put 隱藏 into the bold label of a bullet of its own, which no model is told of` | a warning: the text says `隱藏`, `解鎖` or `完成…後開啟` | take what is locked out of the map section |
| `npcs/npc-g.md: until_flags without afterwards: once '小芮' has left, nobody here can say where to; write a line of what anybody may say of it (appears_when.afterwards)` | a warning: the NPC may leave for good and nothing says where to | add `afterwards` |
| `npcs/npc-g.md: appears_when.afterwards speaks of '白狼' (npcs/npc-h.md), who is not always there (appears_when): it is told whatever flags of theirs hold; leave them out of it` | a warning: the line gives away an NPC who may not have appeared, of this zone or another | leave the name out |
| `npcs/npc-g.md: appears_when.afterwards speaks of '鹽窖', which the README calls hidden: leave it out of it` | a warning: the line gives away a place that is not to be known yet | leave the name out |
| `README.md: the place '塔' has a name of one character, too short to be told from the same character in any other word: no model is told of it as a place of this zone; give it a name of two characters or more` | a warning: a bullet of the map section in bold whose name is one character is no place to the engine | give it a name of two characters or more (`鐘塔`) |
| `README.md: the place '碼頭' speaks of '小芮' (npcs/npc-g.md), who is not always there (appears_when): a place's text is told to the models whatever flags hold; leave them out of it` | a warning: an NPC with `requires_flags` or `until_flags` is named (name, alias or id) in a bullet of the map section | write of them on their own card, which is told only while they may appear |
| `npcs/npc-g.md: appears_when needs mutually exclusive flags 'ends_bad' and 'ends_good' (the NPC can never appear)` | the NPC needs both of a pair that excludes each other | change `appears_when` or the exclusion |
| `flag_rules.relic_shown: prerequisites include mutually exclusive flags 'relic_found' and 'zone-b/tide_bell_tolled' (it can never unlock; the pair is declared in zone 'zone-b')` | `seed audit` over a pack, under `## ✗ shared flags` and after `zones/<zone_id>: ` (the zone of the rule): the pair is met by following the prerequisites from zone to zone, or another zone declares it (`tide_bell_tolled`, shared by zone-b, excludes `zone-a/relic_found`) | as above, in either zone |

## Warnings

A warning never stops a zone from running and never fails `seed audit --strict`, but for a check that was not made to its
end (`## ✗ checks that were not finished`): nothing wrong was found there, and that nothing is wrong is not known, so
`seed play` does not play a pack that must be loaded whole (one with `shared_flags`) either; the server says it in its
log and starts, for the strict audit is what a pack passes before it is deployed. `seed validate` prints a warning after the ✓ line, `seed audit` under a `## ⚠` heading (`Zone.warnings`, the MCP tools' `warnings`), `seed play` and `seed preview` on
stderr as `warning: …` (for a pack with `shared_flags` those of every zone and of the pack).

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `the flag-prerequisite analysis needs more than <n> steps: this zone's flag graph is too large to analyse in one validation (the mutually exclusive prerequisites were not all looked for)` | no prerequisite loops, but the step budget (`max_graph_steps`) was spent before every flag was looked at for exclusive prerequisites; across zones the same is said of `this world pack's flag graph`, whose budget the search for loops across zones shares (`the circular and the mutually exclusive prerequisites across zones were not all looked for`) | split the zone, or shorten its chains of flags |
| `zones/zone-a/npcs/npc-b.md: publicly_known: the name '米拉的學生' holds '米拉' of NPC 'npc-mira' (zones/zone-b/npcs/npc-mira.md), who is not marked publicly_known: the list may tell a player of them before they meet` | a public name holds that of an unmarked NPC of another zone (under `## ⚠ names of NPCs`); often only a title or a given name two people share | nothing, when it gives nothing away; else mark that NPC too, or rename the public one |
| `quests/quest-wolf.md: flag_rules.wolf_met: the quest waits for lantern_lit (prerequisites), and requires_flags does not name it: the flag may be set before the quest is begun` | `prerequisites` say when a quest is told of, `flag_rules` alone when its flags may be set (a rule without a `trigger` is held back until the quest is begun, and is warned of all the same); a warning of the zone, of `seed audit` alone | name the flag in the rule's `requires_flags`, or take it out of `prerequisites` |
| `zones/zone-a/quests/quest-wolf.md: the title '霧裡的白狼' holds '白狼' of NPC 'npc-wolf' (zones/zone-b/npcs/npc-wolf.md), who has a condition for appearing: a single-player game of a pack without shared_flags knows only the zone it plays, and tells its models of this quest before that holds` | a quest names somebody of another zone who is not there yet (under `## ⚠ names of NPCs`, of `seed audit` alone); a shared world, and a pack that declares `shared_flags`, hold the quest back until that NPC may appear | nothing, when the pack is only played as a shared world or the name gives nothing away; else rename the quest, or let it wait for a flag of its own zone (`prerequisites`) |

## Budgets and bounded output

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<file>: <n> more errors are not listed (one file lists its first 50)` | more than 50 errors in one file: they are counted, not kept | fix the listed ones and run again |
| `more than 200 cross-file problems were found: the rest are not listed (the analysis stops there so that one validation stays bounded)` | the cross-file analysis stopped at 200 problems | fix them and run again |
| `this zone declares <n> world flags; more than 2000 is refused for one validation (the reference analysis is bounded)` | over 2,000 flags | split the zone |
| `this zone declares <n> flag-rule and appears_when edges; more than 20000 is refused for one validation (the reference analysis is bounded)` | over 20,000 rule entries | split the zone |
| `this zone's flag rules expand to <n> dependency edges once npc_present is replaced by the NPCs' appears_when requirements; more than 20000 is refused for one validation (the reference analysis is bounded)` | the expanded graph is too large | simplify `npc_present` |
| `this zone's flags without a trigger wait for <n> dependency edges in all (what their quests wait for); more than 20000 is refused for one validation (the reference analysis is bounded)` | quests that declare many flags without a `trigger` wait for many others (`more than 20000 dependency edges once the ways that cannot be are left out`, among the checks that were not finished: what is left of several quests does) | give the flags a `trigger`, or split the quest |
| `the flag-prerequisite analysis needs more than 1000000 steps: this zone's flag graph is too large to analyse in one validation` | the analysis budget is spent | simplify the flag graph |
| `the YAML work of this validation passed its budget: more than <n> nodes are being parsed` | the whole validation (an audit: every zone) parsed too much YAML; the zone stops there | audit a subdirectory at a time |
| `the directories of this validation passed their budget: more than 20000 entries are being listed` | too many directory entries | audit a subdirectory at a time |
| `the files of this validation passed their budget: more than 67108864 bytes are being read` | over 64 MiB of pack files read | audit a subdirectory at a time |

## The audit report

`seed audit ROOT` prints one block per zone: `## ✓ <zone>` for a zone that validates, or a `## ✗` block with its
errors. Exit status: 0 passed; 1 with `--strict` when any zone failed or none was found; 2 when the audit could not
run (also the status the MCP tool `audit_pack` reports for a bad `path`).

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `## ✗ zones/zone-001（10 errors）` | the zone failed with that many errors | fix them |
| `- … <n> more errors are not listed` | the zone had more errors than were kept | fix the listed ones and run again |
| `no zones found (a zone is a directory with environment.yaml)` | nothing below ROOT has an `environment.yaml` (`--strict` exits 1) | point ROOT at the pack root |
| `audit root not found: no-such-dir` | ROOT does not exist (exit 2) | fix the path |
| `- the work of this audit passed its budget; <n> more zones were not validated` | under `## ✗ audit stopped`: the shared YAML budget ran out | audit fewer zones at a time |
| `<path>: a link is not followed (what it points to is never looked at; a zone behind it would not be audited)` | under `## ✗ discovery`: any link below the audited root (a symlink, a junction), whatever it points to; it is never resolved | replace the link with the real files, or audit the link's target directly |
| `<path>: cannot be read during discovery (<reason>)` | under `## ✗ discovery`: a directory could not be listed | fix the permissions |
| `zone id 'zone-b' is stated by more than one zone (zones/zone-b, zones/zone-c): a zone id is unique in a world pack` | under `## ✗ shared flags`: two zones of the pack state one zone id, whether anything names it or not | give each zone its own `zone_id` |
| `zones/zone-c: states no zone_id, which every zone needs when the world pack uses shared_flags or <zone_id>/<flag> references` | under `## ✗ shared flags`: the pack uses `shared_flags` or a `<zone_id>/<flag>` reference and this zone states no `zone_id` | add `zone_id` to the zone's `environment.yaml` |
| `the zones' main cycles are not of one length (240 minutes in 'zone-a'; 1440 minutes in 'zone-b'): a world pack that declares shared_flags needs the same in every zone (the first of `cycles`; 1440 minutes in a zone that declares none)` | under `## ✗ shared flags`: the phases of the main cycle add up to another number of minutes in some zone (RFC-0002 §2.5) | make the `duration_min` of the first cycle's phases add up to one length in every zone; the phases themselves may differ |
| `the world pack 'mypack' holds another world pack at 'examples/mini' (it has a world-pack.yaml of its own): keep one world pack outside the directory of another` | under `## ✗ shared flags`: a zone below the pack is read with another `world-pack.yaml`, nearer to it, so the zones are not one world: `zones_of_pack` refuses the pack, and a pack with `shared_flags` is not played | move the inner pack out |
| `circular flag prerequisites across zones (via requires_flags / appears_when of npc_present): zone-a/relic_found → zone-b/tide_message_delivered → zone-a/relic_found` | under `## ✗ shared flags`: the `requires_flags` of the whole pack, `npc_present` expanded into the NPCs' `appears_when` (a node per `<zone_id>/<flag>`), loop in a way no zone shows by itself (through two zones or more, or by an NPC of another zone that a quest's title names); the whole loop is listed (a long one keeps both ends). In a pack without `shared_flags` it is a warning under `## ⚠ played as one shared world` that ends `: in a shared world, where every zone counts, it never can`: a single-player game plays its zones one by one, and only a load of the whole pack (`zones_of_pack`, a shared world) is refused | break the loop in one of the zones, or give the flag a `trigger` |
| `zones/zone-a/quests/quest-lighthouse.md: flag_rules.met_ghost: the id of a world flag holds 'ghost' of NPC 'npc-shade' (zones/zone-a), who appears to some players alone (its appears_when names a player-scope flag): a world flag's id is public, so it may not name such an NPC` | under `## ✗ shared flags`: a `scope: world` flag's id holds the id, name or an alias of an NPC whose `appears_when` names a `player` scope flag (RFC-0003 §2.3: a world flag's id is public). Compared folded: NFKC, no invisible characters, no case; a name with Latin letters on word boundaries (`_` and `-` are boundaries), any other as a substring | rename the flag, or let the NPC appear on `world` flags alone |
| `audit could not run: directories below the audit target are nested more than 32 levels deep` | the walk went past 32 levels (exit 2) | flatten the tree, or audit a subdirectory |
| `more than <n> zones below <root>: the walk stopped at the cap` | (MCP `audit_pack`: at most 500 zones) | audit a subdirectory |
| `internal error while validating this zone (<exception class>)` | the zone provoked an unexpected error; the audit went on | report it with the zone's files |

```text
$ seed audit broken-pack --strict
# World-pack validation

Every zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.

## ✗ zones/zone-001（10 errors）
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
```
