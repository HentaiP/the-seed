# 🔌 `scripts/seed_mcp.py` — MCP 標準接口（離線）

[`ROADMAP.md`](../ROADMAP.md) Phase 1 的「AI Agent 協作標準接口（MCP / JSON Schema）」：任何支援 MCP 的程式碼代理，都能直接讀 The Seed 的規格與範本、在寫入磁碟**之前**驗證新區域，並在同一個 session 裡跑完「寫入 → 驗證 → 修正」迴圈。整個過程不需要網路，也不需要安裝 MCP SDK——只用標準庫與 PyYAML。

## 這是什麼

一個跑在 stdio 上的 JSON-RPC 2.0 伺服器（換行分隔，一行一個訊息），把 `kernel/runtime` 已經有的驗證能力與 `templates/` 的範本暴露成工具。

**驗證邏輯不是另外寫一份。** `validate_zone` 直接呼叫 `kernel/runtime/seed_runtime.py` 的 `load_zone`，`audit_pack` 直接呼叫 `run_audit`，所以 MCP 給代理的錯誤訊息，跟 `python kernel/runtime/seed_runtime.py --audit ...` 印出來的是同一套程式產生的（`audit_pack` 的 `report` 就是那份報告原文）。代理不必猜格式，也不必先寫檔才踩到錯誤。

**兩個角色。** 大部分工具是唯讀的：讀規格、讀範本、驗證、稽核。唯一會寫東西的是 `validate_zone_files`：它把你給的檔案內容組進一個私有的 `tempfile.TemporaryDirectory()`，用同一套嚴格載入器驗證，呼叫結束就刪掉——代理可以「先在記憶體裡改到通過，再落地」。

## 啟動

```bash
# --root 是受信任的世界包根目錄（預設：目前目錄）；區域路徑都相對於它
python3 scripts/seed_mcp.py --root .

# 測試（完全離線，會自己起伺服器子行程）
python3 scripts/test_seed_mcp.py
```

需要 Python 3.10+ 與 PyYAML。stdout 只輸出協定訊息，其餘一律走 stderr；伺服器不寫 `.pyc`，也不碰磁碟上任何其他位置。

## 工具一覽

| 工具 | 用途 | 寫入 |
| :--- | :--- | :--- |
| `list_templates` | 列出 `templates/` 的每個範本（名稱、一行說明、大小） | 否 |
| `get_template {name}` | 取得範本全文；`name` 只能是清單裡的檔名（allowlist，不是路徑） | 否 |
| `get_spec {name}` | 取得規格全文；白名單：`KERNEL_SPEC`、`CORE_MECHANICS_SPEC`、`NEXUS_PROTOCOL`、`RUNTIME_README`、`WORLD_PACK_SCHEMA`、`SENSORY_BUS_SCHEMA`、`COMBAT_PHYSICS_SCHEMA`、`AI_COLLABORATION` | 否 |
| `validate_zone {path}` | 用 runtime 的嚴格載入器驗證 `--root/<path>` 這個區域目錄 | 否 |
| `validate_zone_files {files, world_pack?}` | 還沒寫檔就能驗證：`{relpath: 內容}` 加選填的 `world-pack.yaml` 內容，寫進暫存目錄後用同一套載入器驗證 | 只寫私有暫存目錄 |
| `audit_pack {path}` | 對 `--root/<path>` 跑 `--audit --strict`，回傳報告與結束碼 | 否 |
| `nexus_convert {avatar, target_profile}` | 用 `scripts/nexus_convert.py` 的規則轉換角色，回傳含 `integrity_hash` 的 packet | 否 |
| `scaffold_zone {zone_id, name, en_name?}` | 依 `templates/` 產生最小合規區域（回傳內容、不寫檔），本身可以通過 `validate_zone_files` | 否 |

每個工具都有 `inputSchema`（JSON Schema，`additionalProperties: false`）與 `outputSchema`；成功與失敗都是**一般的工具結果**，不是 JSON-RPC 錯誤。`structuredContent` 帶著同一份資料的機器可讀版本，`content` 是給人或代理直接讀的文字。

`ok: false` 一律對應 `isError: true`：可能是輸入不合法（路徑、檔名、大小、形狀），也可能是驗證真的沒過。`ok: true` 代表這個工具把它該做的事做完了；對 `validate_zone`／`validate_zone_files`／`audit_pack` 而言就是「沒有錯誤」。

### `validate_zone` 與 `validate_zone_files` 的回傳

```json
{
  "ok": false,
  "errors": ["environment.yaml: smell.primary_notes is required"],
  "zone_id": "zone-x",
  "npcs": [],
  "quests": ["q-x"],
  "flags": ["x_done"]
}
```

`ok` 為 true 時 `errors` 是空陣列。`validate_zone_files` 的 `files` 只收這幾種 relpath：`README.md`、`environment.yaml`、`npcs/<slug>.md`、`quests/<slug>.md`（slug 為 `[a-z0-9][a-z0-9-]{0,63}`）。`personas/` 目前不在 runtime 的資料格式裡，所以不收——等 runtime 支援再說。

## 用戶端設定

把這段放進支援 MCP 的用戶端設定（`command` 換成你環境裡的 Python，`--root` 指向世界包根目錄）：

```json
{"mcpServers": {"the-seed": {"command": "python", "args": ["scripts/seed_mcp.py", "--root", "."]}}}
```

`--root` 的相對路徑以啟動時的工作目錄為準。要驗證別的倉庫裡的世界包，把 `--root` 指到那個倉庫；`templates/` 與規格仍然讀本倉庫（`scripts/seed_mcp.py` 所在的 checkout），不受 `--root` 影響。

## 寫入 → 驗證 → 修正

1. `get_spec {name: "RUNTIME_README"}` 讀「資料格式」，`get_template` 讀要抄的形狀。
2. `scaffold_zone` 取得起點：回傳的 `files` 加上 `world_pack`。
3. 直接改 `files`（不必先寫檔），整包交給 `validate_zone_files`。
4. 依 `errors` 修正，重複到 `ok: true`。
5. 寫進磁碟後，用 `validate_zone` 複驗同一組檔案，再用 `audit_pack` 確認整個世界包——`--strict` 下任何區域不合格、或根本找不到區域，都算失敗。

`scaffold_zone` 產生的區域本身就會通過 `validate_zone_files`（測試會確認這件事），但它是範本等級的起點：文案、數值、`maintainers`、範本內文提到的索引連結都還要換成你自己的內容。旗標名稱會依 `zone_id` 換成 `<zone_id>_intro_done`，NPC 與任務的 id 也會帶上 `zone_id`，避免多個區域撞號。

## 協定

- 換行分隔的 JSON-RPC 2.0，一行一個物件。
- 方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`。
- `initialize` 支援 `2025-11-25`、`2025-06-18`、`2025-03-26`：用戶端要求的版本在清單裡就照抄，否則回最新支援的版本。能力宣告是 `{"tools": {"listChanged": false}}`，`serverInfo.name` 固定為 `the-seed`。
- 錯誤碼：未知方法 `-32601`、參數不是物件或缺必填欄位 `-32602`、不是合法 JSON `-32700`（`id` 為 `null`）。批次陣列不支援（回 `-32600`）。
- 通知（沒有 `id`）永遠不回覆，`notifications/*` 也一律不回。
- 單行請求上限 1 MiB：超過就回一個錯誤，然後繼續服務（伺服器會先把該行剩下的位元組讀掉，協定不會因此錯位）。
- 單次工具回傳的文字上限 256 KiB：超過會截斷並附上標記。

## 信任邊界與限制

- **不連網**：沒有任何 socket，不呼叫外部服務。
- **不執行外部程式**：不 spawn 子行程，也不把使用者給的內容當程式執行。
- **只有私有暫存目錄會被寫入**：`validate_zone_files` 用 `tempfile.TemporaryDirectory()` 組出 `<tmp>/world-pack.yaml` 與 `<tmp>/zones/zone/...`；成功、驗證失敗、丟錯都會在呼叫結束時刪除。
- **路徑規則**：所有路徑都相對於 `--root`。絕對路徑、`..`、NUL、反斜線、`~`、磁碟機代號一律拒絕；每一段都不能是符號連結；解析後必須留在 `--root` 內。`templates/` 與規格永遠讀本倉庫。
- **`--root` 就是你的信任宣告**：它底下的東西會被讀進驗證器。從網路下載的世界包，請自己判斷是否信任（與 `kernel/runtime/README.md` 的說明一致）。
- 已知限制：
  - `validate_zone_files` 的規格上限是 64 個檔案、單檔 256 KiB、總量 2 MiB；但單行 JSON-RPC 上限 1 MiB 更嚴，實務上單次請求塞不到 2 MiB。
  - `nexus_convert` 的 `target_profile` 只接受 `scripts/nexus_convert.py` 目前的三個世界設定檔（schema 的 enum 就是那份清單）。
  - 驗證結果只反映 runtime 目前支援的格式；`boss.md`、`item.md`、`skill.yaml`、`audio.md`、`guild.md` 這些範本還沒有 runtime 層級的驗證，`scaffold_zone` 也不會產生它們。
