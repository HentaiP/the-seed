# MCP: the world-pack tools for coding agents

Source: `theseed.mcp` (`tools.py`: the eight tools, no transport; `stdio.py`: JSON-RPC 2.0 over stdin/stdout). The same
tools are served over HTTP by `seed-server` (see [server-and-docker.md](server-and-docker.md)), byte for byte the same
answers. The longer reference, in Chinese, is [`docs/MCP.md`](../../../../docs/MCP.md).

The server is offline: no network, no subprocess, nothing written except a private scratch directory that
`validate_zone_files` uses and removes. All paths are relative to `--root`, the pack root you trust.

## Starting it

```bash
seed-mcp --root kernel/runtime/examples/mistweir
seed-mcp --root pack --checkout /path/to/the-seed
python scripts/seed_mcp.py --root .
```

- `--root` (default `.`) is the trusted pack root, opened once at startup and held: later renames or links cannot
  redirect it.
- Templates and specs come from a checkout of the repository, not from the package: an editable install from a
  checkout (or `scripts/seed_mcp.py`) serves its own checkout; an installed copy outside any checkout needs
  `--checkout`, or it exits 2 with one line naming that option.
- A `--root` that does not exist: `seed_mcp: --root 'no-such-pack' cannot be used: not found` (exit 2). stdout carries
  protocol messages only; diagnostics go to stderr.
- SIGTERM, SIGHUP and SIGINT (Ctrl+C) end it (exit 143, 129 or 130; on Windows Ctrl+Break, 149, which an idle server acts on with the next line only: close its input to end it, exit 0) after a running
  call's scratch directory is removed, and none of them cuts its creation or removal in half; a server started with
  one of them ignored (a background job, `nohup`) keeps ignoring it.

A client configuration (the command is any Python 3.11+ interpreter; on Windows the launcher `py` with `-3.11` works):

```json
{"mcpServers": {"the-seed": {"command": "python3", "args": ["scripts/seed_mcp.py", "--root", "."]}}}
```

## The protocol

Newline-delimited JSON-RPC 2.0, one message per line (at most 1 MiB). Methods: `initialize`,
`notifications/initialized`, `ping`, `tools/list`, `tools/call`. Protocol versions `2025-11-25`, `2025-06-18` and
`2025-03-26` (another requested version is answered with `2025-11-25`); batches only in a `2025-03-26` session (at most
16 requests run, at most 1,024 members, and the answers bounded in bytes: past either bound the batch gets one error).
`tools/list` has no pagination. A real session against the example pack, request then response:

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "example-agent", "version": "1.0"}}}
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-11-25","capabilities":{"tools":{"listChanged":false}},"serverInfo":{"name":"the-seed","version":"0.2.0"},"instructions":"The Seed 世界包工具伺服器：唯讀規格與範本、離線的區域驗證。所有路徑都相對於 --root 指定的世界包根目錄；不連網、不執行外部程式，validate_zone／validate_zone_files／audit_pack 只會寫入私有暫存目錄（呼叫結束即刪除）。建議流程：get_spec／get_template 讀規格 → scaffold_zone 取得起點 → validate_zone_files 在寫入磁碟前驗證 → 依 errors 修正 → 寫檔後用 validate_zone 與 audit_pack 複驗。"}}
{"jsonrpc": "2.0", "method": "notifications/initialized"}
{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
```

(The notification gets no answer; `tools/list` answers with the eight tools below. `serverInfo.version` is the
packages' version, `0.2.0`.) Before `initialize` only `ping` works: `tools/list` and
`tools/call` answer `-32002`.

## The eight tools: input schemas from `tools/list`

Every input schema has `"type": "object", "additionalProperties": false`; every output carries `ok` (and `error` on a
failure). Copied from the session's `tools/list` answer (descriptions kept, in the server's language):

```json
{"name": "list_templates", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {}}}
{"name": "get_template", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 128, "description": "list_templates 列出的檔名（例：quest.md），不是路徑"}}, "required": ["name"]}}
{"name": "get_spec", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"name": {"type": "string", "enum": ["AI_COLLABORATION", "COMBAT_PHYSICS_SCHEMA", "CORE_MECHANICS_SPEC", "KERNEL_SPEC", "NEXUS_PROTOCOL", "RUNTIME_README", "SENSORY_BUS_SCHEMA", "WORLD_PACK_SCHEMA"], "description": "規格名稱（白名單）"}}, "required": ["name"]}}
{"name": "validate_zone", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 512, "description": "區域目錄，相對於 --root（例：zones/zone-001）；不可是絕對路徑，不可含 .."}}, "required": ["path"]}}
{"name": "validate_zone_files", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"files": {"type": "object", "minProperties": 1, "maxProperties": 64, "propertyNames": {"pattern": "^(?:README\\.md|environment\\.yaml|(?:npcs|quests)/[a-z0-9][a-z0-9-]{0,63}\\.md)$"}, "additionalProperties": {"type": "string", "maxLength": 262144}, "description": "relpath → 檔案內容。relpath 只能是 README.md、environment.yaml、npcs/<slug>.md、quests/<slug>.md（slug 為 [a-z0-9][a-z0-9-]{0,63}）；最多 64 個檔案，單檔最多 256 KiB（UTF-8 位元組），合計最多 2 MiB"}, "world_pack": {"type": "string", "maxLength": 262144, "description": "world-pack.yaml 的內容；不給就沒有世界設定檔，驗證會回報找不到它"}}, "required": ["files"]}}
{"name": "audit_pack", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 512, "description": "要稽核的目錄，相對於 --root（. 是整個世界包）；不可是絕對路徑，不可含 .."}}, "required": ["path"]}}
{"name": "nexus_convert", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"avatar": {"type": "object", "additionalProperties": false, "required": ["avatar_id", "display_name", "origin_world"], "description": "來源世界的角色（欄位與 nexus/character-conversion.schema.json 一致）", "properties": {"avatar_id": {"type": "string", "pattern": "^[a-z0-9_-]{3,40}$", "minLength": 3, "maxLength": 40, "description": "角色 id，[a-z0-9_-]{3,40}"}, "display_name": {"type": "string", "minLength": 1, "maxLength": 48, "description": "顯示名稱（最多 48 字元）"}, "origin_world": {"type": "string", "minLength": 1, "maxLength": 200, "description": "來源世界名稱（最多 200 字元）"}, "skills": {"type": "object", "maxProperties": 256, "propertyNames": {"minLength": 1, "maxLength": 64}, "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 1000}, "description": "技能名稱 → 熟練度（0–1000 的整數）"}, "suspended_skills": {"type": "object", "maxProperties": 256, "propertyNames": {"minLength": 1, "maxLength": 64}, "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 1000}, "description": "先前被擱置的技能（形狀同 skills）；轉入有魔法的世界時會恢復"}, "height_m": {"type": "number", "minimum": 0.8, "maximum": 2.6, "description": "身高（公尺）"}, "combat_level_normalized": {"type": "integer", "minimum": 1, "maximum": 200, "description": "標準化戰鬥等級"}, "titles": {"type": "array", "maxItems": 64, "description": "榮譽稱號", "items": {"type": "string", "minLength": 1, "maxLength": 200}}, "exclusive_items_count": {"type": "integer", "minimum": 0, "description": "來源世界專屬物品的數量（轉換時封存）"}}}, "target_profile": {"type": "string", "enum": ["ballistic_frontier", "floating_tower_melee", "winged_fantasy_realm"], "description": "目標世界設定檔（scripts/nexus_convert.py 的 WORLD_PROFILES）"}}, "required": ["avatar", "target_profile"]}}
{"name": "scaffold_zone", "inputSchema": {"type": "object", "additionalProperties": false, "properties": {"zone_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,31}$", "minLength": 1, "maxLength": 32, "description": "區域 id，[a-z0-9][a-z0-9-]{0,31}；NPC、任務與旗標的 id 都由它衍生"}, "name": {"type": "string", "minLength": 1, "maxLength": 80, "description": "區域名稱（最多 80 字元；不可含 =）"}, "en_name": {"type": "string", "maxLength": 120, "description": "英文名稱（選填，最多 120 字元；省略時同 name；不可含 =）"}}, "required": ["zone_id", "name"]}}
```

| Tool | Does | Structured output (beyond `ok`) | Writes |
| :--- | :--- | :--- | :--- |
| `list_templates` | lists `templates/` (name, one-line description, size) | `templates` | no |
| `get_template` | one template's text, by a name from the list (not a path) | `name`, `bytes`, `truncated`, `text` | no |
| `get_spec` | one spec, by an allowlisted name | `name`, `path`, `bytes`, `truncated`, `text` | no |
| `validate_zone` | the strict loader on `<root>/<path>` | `errors`, `zone_id`, `npcs`, `quests`, `flags` | no |
| `validate_zone_files` | the strict loader on files you pass (README, environment, `npcs/`, `quests/` only; **no `personas/`**: persona files are deliberately not uploaded; put the zone under `--root` and use `validate_zone`, which reads them) | `errors`, `zone_id`, `npcs`, `quests`, `flags` | a private scratch directory, removed at once |
| `audit_pack` | `seed audit --strict` on `<root>/<path>` | `exit_status` (0, 1, 2), `report` | no |
| `nexus_convert` | converts an avatar to a target world profile | `packet` | no |
| `scaffold_zone` | a minimal valid zone from `templates/` | `files`, `world_pack` | no |

## Calls from the session

`validate_zone`:

```json
{"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "validate_zone", "arguments": {"path": "zones/zone-001"}}}
{"jsonrpc":"2.0","id":6,"result":{"content":[{"type":"text","text":"✓ zones/zone-001：通過驗證（zone_id zone-001）\n- NPC 2：npc-mw-ferry-girl, npc-mw-lamp-warden\n- 任務 1：q-mw-shallows-lanterns\n- 旗標 3：mw_beast_driven_off, mw_beast_slain, mw_shallows_relit"}],"structuredContent":{"ok":true,"errors":[],"zone_id":"zone-001","npcs":["npc-mw-ferry-girl","npc-mw-lamp-warden"],"quests":["q-mw-shallows-lanterns"],"flags":["mw_beast_driven_off","mw_beast_slain","mw_shallows_relit"]},"isError":false}}
```

`scaffold_zone` (the response's text begins as below and then holds the same `files` and `world_pack` as one fenced
JSON object, so a client that reads only text can use them; `structuredContent` is
`{"ok": true, "files": {...}, "world_pack": "..."}` with the four files):

```json
{"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "scaffold_zone", "arguments": {"zone_id": "zone-002", "name": "霧港"}}}
```

```text
已依 templates/ 產生區域 zone-002（4 個檔案；尚未寫入磁碟）
- README.md（1915 bytes）
- environment.yaml（1655 bytes）
- npcs/npc-zone-002-keeper.md（2124 bytes）
- quests/q-zone-002-intro.md（2804 bytes）
- world_pack：world-pack.yaml（687 bytes）
旗標：zone_002_intro_done；NPC id：npc-zone-002-keeper；任務 id：q-zone-002-intro
下一步：把下面 JSON 的 files 與 world_pack 交給 validate_zone_files，errors 清空後再寫入磁碟。
```

The ids come from `zone_id` alone: NPC `npc-<zone_id>-keeper`, quest `q-<zone_id>-intro`, flag `<zone_id>` with `-`
replaced by `_` plus `_intro_done` (`z_` in front when it starts with a digit). `name` and `en_name` may not contain
`=`. The templates' commented-out optional blocks (`cycles`, `aliases`, `appears_when`, `flag_rules`) come along, and
where one names the templates' example flag it names this zone's flag, so uncommenting any of them leaves a zone that
still validates. The files are template text: replace it with your own. `kernel/skills/the-seed-kernel/scripts/new_zone.py` writes them to disk
through `theseed.fs.SaveRoot` (exclusively, never through a link or a junction; see [SKILL.md](../SKILL.md)).

`validate_zone_files` with the scaffold's `files` and `world_pack` answered `ok: true`. With `smell:` renamed to
`aroma:` in `environment.yaml` (two files and the manifest sent):

```json
{"jsonrpc":"2.0","id":9,"result":{"content":[{"type":"text","text":"✗ validate_zone_files：2 個錯誤\n- environment.yaml: unknown key 'aroma'\n- environment.yaml: smell.primary_notes is required"}],"structuredContent":{"ok":false,"errors":["environment.yaml: unknown key 'aroma'","environment.yaml: smell.primary_notes is required"],"zone_id":"zone-002","npcs":["npc-zone-002-keeper"],"quests":[],"flags":[]},"isError":true}}
```

`audit_pack`:

```json
{"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "audit_pack", "arguments": {"path": "."}}}
{"jsonrpc":"2.0","id":10,"result":{"content":[{"type":"text","text":"# World-pack validation\n\nEvery zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.\n\n## ✓ zones/zone-001"}],"structuredContent":{"ok":true,"exit_status":0,"report":"# World-pack validation\n\nEvery zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.\n\n## ✓ zones/zone-001"},"isError":false}}
```

`nexus_convert` (`boat_poling` is a skill the target profile does not map: 80% of it is kept):

```json
{"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "nexus_convert", "arguments": {"avatar": {"avatar_id": "rui_ferry", "display_name": "小芮", "origin_world": "mistweir-example", "skills": {"one_handed_sword": 120, "tracking_scouting": 640, "boat_poling": 900}, "height_m": 1.52, "combat_level_normalized": 8}, "target_profile": "ballistic_frontier"}}}
```

```json
{"schema":"the-seed/nexus-avatar/v1","avatar_id":"rui_ferry","display_name":"小芮","origin_world":"mistweir-example","target_world":"ballistic_frontier","height_m":1.52,"combat_level_normalized":8,"skills":{"photon_melee_blade":102,"tactical_recon":640,"boat_poling":720},"suspended_skills":{},"titles":[],"vaulted_origin_assets":{"currency_vaulted":true,"exclusive_items_count":0},"integrity_hash":"sha256:6d5792e6939b8898a60ff769ec1b417b21a720651c428ef8697c3fb09a8121c5"}
```

(That is the response's `structuredContent.packet`; `seed nexus --convert avatar.json --target ballistic_frontier`
printed the same packet from the same avatar.)

## Errors: tool results and JSON-RPC errors

A problem with the arguments, a refused path or a failed validation is a normal tool result with `isError: true`, so
the agent can read it and fix its call:

```json
{"jsonrpc":"2.0","id":12,"result":{"content":[{"type":"text","text":"path must not contain empty, '.' or '..' segments: '../outside'"}],"structuredContent":{"ok":false,"errors":[],"zone_id":null,"npcs":[],"quests":[],"flags":[],"error":"path must not contain empty, '.' or '..' segments: '../outside'"},"isError":true}}
{"jsonrpc":"2.0","id":13,"result":{"content":[{"type":"text","text":"invalid input: missing argument(s) ['path']; unknown argument(s) ['zone']; allowed arguments: ['path']"}],"structuredContent":{"ok":false,"errors":[],"zone_id":null,"npcs":[],"quests":[],"flags":[],"error":"invalid input: missing argument(s) ['path']; unknown argument(s) ['zone']; allowed arguments: ['path']"},"isError":true}}
```

Only a call that cannot reach a tool is a JSON-RPC error (`-32602` for a missing `name`, a non-object `arguments`, or an
unknown tool; `-32601` an unknown method; `-32700` invalid JSON; `-32600` an invalid request):

```json
{"jsonrpc":"2.0","id":14,"error":{"code":-32602,"message":"unknown tool: write_file"}}
```

If no trusted temporary directory can be made for `validate_zone_files` (`TMPDIR` absent, unusable or untrusted, or
the system defaults all refuse), the tool result is that same stable message every time — the private scratch
directory is unavailable — and it names no host path; which candidate was tried and why it was refused (bounded) is
written to the server's stderr for its operator. A scratch directory that fails after it was made (a write that
finds the disk full or too many files open, the directory moved or replaced during the call, a read-back that
cannot reopen it) is answered with the same message, what happened going to stderr, and is still removed. The
other tools, which do not write, are not affected.

## Limits

| Limit | Value |
| :--- | :--- |
| One request line | 1 MiB |
| One tool result (`content` and `structuredContent` together) | 256 KiB; long texts are cut with `…（內容超過上限，已截斷）`, and a cut audit report starts with the full count of failed blocks |
| `validate_zone_files` | 64 files, 256 KiB each, 2 MiB in all (`world_pack` included) |
| `errors[]` | 200 entries (the last says how many more), 32 KiB in all; one message 4 KiB |
| `audit_pack` | 500 zones; the validation budgets of [world-pack-format.md](world-pack-format.md) |
| Paths | relative to `--root`; no absolute path, `..`, `.`, empty segment, backslash, `~`, drive letter; at most 512 characters; no link on the way |
| Windows device names | `CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9` refused as file stems |

The server is single-threaded: one call at a time. Validation reads the real tree below `--root` (no copy), so a pack
being edited during a call can give a mixed result; validate when nothing is writing.

## The loop an agent should run

1. `get_spec {"name": "RUNTIME_README"}` and `get_template` for the shapes (or read
   [world-pack-format.md](world-pack-format.md)).
2. `scaffold_zone` for a starting point.
3. Edit the `files` in memory and send them, with `world_pack`, to `validate_zone_files`.
4. Fix every entry of `errors`; repeat until `ok` is true.
5. Write the files, then `validate_zone` on the written zone and `audit_pack {"path": "."}` on the pack.
6. Personas cannot go through `validate_zone_files`: write them into the zone and check with `validate_zone` (or
   `seed validate`).
