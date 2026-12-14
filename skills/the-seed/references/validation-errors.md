# Validation errors: what they say, what they mean, how to fix them

The strict loader (`theseed.pack`) lists **every** problem of a zone and runs nothing until the list is empty.
`seed validate`, `seed audit`, `seed play`, `seed preview`, `seed probe` and the MCP tools `validate_zone`,
`validate_zone_files` and `audit_pack` all print the same messages, because they run the same code.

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
| `README.md: zone_id 'zone-01' does not match environment.yaml 'zone-001'` | the two state different zone ids | make them equal |
| `environment.yaml: zone_id is required when README.md or a quest declares a zone_id` | a README or quest states `zone_id` and `environment.yaml` does not | add `zone_id` to `environment.yaml` |

## `npcs/*.md`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| ````npcs/npc-i.md: NPC cards take no frontmatter; put everything in the single ```yaml block```` | the card starts with `---` | move every key into the yaml block |
| ````npcs/npc-e.md: must contain exactly one ```yaml block and no other code fences```` | zero, two or more code fences | keep one ```` ```yaml ```` block |
| `<where>: yaml block must be a mapping` | the block is not a mapping | write keys |
| `<where>: npc_id is required` | `npc_id` or `name` is missing | add it |
| `<where>: appears_when must be {requires_flags: [flag names]}` | another key, or names that are not flag names | write `appears_when: {requires_flags: [...]}` |
| `<where>: persona must be a mapping` | `persona` is missing or not a mapping | add the `persona:` section |
| `<where>: persona.speech_style is required` | no speech style | add one |
| `npcs/npc-a.md: persona.knowledge_scope must have non-empty knows and does_not_know lists` | both lists are needed, each with at least one item | add the missing list |
| `<where>: persona.daily_routine must map phase ids to text` | empty, or a value that is not text | map phase ids to what the NPC does |
| `npcs/npc-j.md: daily_routine keys ['dusk', 'noon'] are not phases of this zone` | routine keys that are not phase ids (the default ones are `morning`, `afternoon`, `evening`, `night`) | use the zone's phase ids |
| `npcs/npc-f.md: contains invisible format characters (U+200B); zero-width, bidi and similar characters are refused` | an invisible format character anywhere in the file (U+200C and U+200D are allowed) | delete it; editors and copy-paste insert them silently |
| `identity '阿紅' is used by both npc-b.md and npc-c.md` | two NPCs share an `npc_id`, `name` or alias, as a reader sees them | rename one |
| `npcs/npc-b.md: appears_when flag 'door_open' is not declared in this zone` | the NPC waits for a flag no quest declares | declare the flag in a quest, or fix the name |
| `npcs/npc-g.md: appears_when needs mutually exclusive flags 'ends_bad' and 'ends_good' (the NPC can never appear)` | the NPC needs both of a pair that excludes each other | change `appears_when` or the exclusion |

## `personas/*.md`

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<where>: personas need frontmatter (templates/persona.md)` | no frontmatter | start from `templates/persona.md` |
| `<where>: frontmatter is larger than 4 KiB` | the persona frontmatter is over 4 KiB | keep only the six keys |
| `personas/npc-d.md: license is required` | one of the six keys is missing (`persona_id`, `npc_id`, `tier`, `version`, `source`, `license`) | add it |
| `<where>: npc_id 'npc-x' is not an NPC of this zone` | the persona's `npc_id` names no NPC card | use the card's exact `npc_id` |
| `<where>: npc_id <id> already has a persona (<file>)` | two personas for one NPC | merge them |
| `persona_id <id> is used by both <file> and <file>` | a repeated `persona_id` | rename one |
| `<where>: body is larger than 256 KiB before HTML comments are stripped` | the raw body is over 256 KiB | shorten it |
| `<where>: HTML comment is not terminated` | a `<!--` without `-->` | close the comment |
| `<where>: body is larger than 24 KiB (UTF-8)` | over 24 KiB once comments are removed | shorten it: this text goes into every writer request that carries it |
| `personas/npc-d.md: the body must be prose (code fences are refused)` | ` ``` ` or `~~~` anywhere, even inside a quote or a list | rewrite it as prose |
| `<where>: a body line may not start with '=====' (that delimiter belongs to the persona block)` | a line that could close the engine's persona block | reword the line |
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
| `<where> flag_rules.<flag>.<key>: must be a list of names` | `requires_flags`, `excludes_flags`, `phases` or `npc_present` is not a list of names | fix the list |
| `<where> flag_rules.<flag>.trigger: must be text` | an empty or non-text trigger | write the condition |
| `flag_rules.door_open.requires_flags: 'ghost_flag' is not declared in this zone` | a required or excluded flag no quest declares | declare it, or fix the name |
| `flag_rules.lights_on.requires_flags: refers to itself` | a rule that requires or excludes its own flag | remove it |
| `flag_rules.torn: a flag cannot be both required and excluded` | the same flag in both lists | keep one |
| `flag_rules.door_open.phases: 'noon' is not a phase of this zone` | a phase id the zone does not have | use the zone's phase ids |
| `flag_rules.door_open.npc_present: 'npc-z' is not an NPC of this zone` | an NPC id the zone does not have | use an `npc_id` of the zone |
| `flag_rules.<flag>: defined in both <file> and <file>` | two quests define a rule for the same flag | keep the rule in one quest |
| `circular flag prerequisites (via requires_flags / appears_when of npc_present): door_open → key_found → door_open` | the prerequisites loop (an `npc_present` NPC's `appears_when` counts) | break the loop |
| `flag_rules.both_ends: prerequisites include mutually exclusive flags 'ends_bad' and 'ends_good' (it can never unlock)` | the flag needs both of an excluded pair | change its requirements |
| `quests/<file>: zone_id <id> does not match environment.yaml <id>` | a quest states another zone id | make them equal |

## Budgets and bounded output

| Message | Meaning | Fix |
| :--- | :--- | :--- |
| `<file>: <n> more errors are not listed (one file lists its first 50)` | more than 50 errors in one file: they are counted, not kept | fix the listed ones and run again |
| `more than 200 cross-file problems were found: the rest are not listed (the analysis stops there so that one validation stays bounded)` | the cross-file analysis stopped at 200 problems | fix them and run again |
| `this zone declares <n> world flags; more than 2000 is refused for one validation (the reference analysis is bounded)` | over 2,000 flags | split the zone |
| `this zone declares <n> flag-rule and appears_when edges; more than 20000 is refused for one validation (the reference analysis is bounded)` | over 20,000 rule entries | split the zone |
| `this zone's flag rules expand to <n> dependency edges once npc_present is replaced by the NPCs' appears_when requirements; more than 20000 is refused for one validation (the reference analysis is bounded)` | the expanded graph is too large | simplify `npc_present` |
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
