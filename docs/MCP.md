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

每個工具都有 `inputSchema`（JSON Schema，`additionalProperties: false`；沒有必填欄位時就不帶 `required`）與 `outputSchema`。**輸入的問題也是工具結果**：參數缺漏、多出不認得的參數、型別或範圍不對、路徑不合法，都是 `isError: true` 的一般結果，代理可以讀錯誤訊息自己修正。JSON-RPC 錯誤只留給「連工具都叫不出來」的情況：`tools/call` 少了 `name`、`arguments` 不是物件、工具名稱不存在（都是 `-32602`）。`structuredContent` 帶著同一份資料的機器可讀版本，`content` 是給人或代理直接讀的文字；兩者描述同一件事，也共同受 256 KiB 上限約束。

`ok: false` 一律對應 `isError: true`：可能是輸入不合法（路徑、檔名、大小、形狀），也可能是驗證真的沒過。`ok: true` 代表這個工具把它該做的事做完了；對 `validate_zone`／`validate_zone_files`／`audit_pack` 而言就是「沒有錯誤」。

`scaffold_zone` 的 `files` 與 `world_pack` 除了在 `structuredContent`，也以一段 `json` 圍籬完整附在 `content[0].text` 裡（整份回傳仍在上限內）——只讀文字內容的用戶端也能直接解析後交給 `validate_zone_files`，不必依賴 2025-03-26 之後才有的 `structuredContent`。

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
- `id` 只接受字串或整數（JSON-RPC 允許的 `null`、布林、浮點數一律回 `-32600`）：用戶端用什麼就照抄回去。
- 錯誤碼：未知方法 `-32601`（含帶著 `id` 的 `notifications/*`）、`tools/call` 的封包本身不合法（缺 `name`、`arguments` 不是物件、工具不存在）或 `params` 不是物件 `-32602`、不是合法 JSON `-32700`（`id` 為 `null`）。
- `-32700` 也擋下那些能解析、但無法原樣寫回 UTF-8 JSON 的請求：未成對的代理對跳脫（`"\ud800"`，成對的會組成一個字元）、`NaN`／`Infinity`／`1e999`、以及深到會把遞迴用盡的嵌套（例如一整行 `[`）。
- 伺服器只回應用戶端的請求：通知（沒有 `id`）不回，用戶端回覆給伺服器的 `result`／`error` 訊息直接忽略。
- 單行請求上限 1 MiB（不含行尾換行；`\n` 與 `\r\n` 都算行尾）：超過就回一個錯誤，然後繼續服務（伺服器會先把該行剩下的位元組讀掉，協定不會因此錯位）。
- 單次工具回傳的文字上限 256 KiB：超過會截斷並附上標記。
- **批次陣列不支援（有意偏離 2025-03-26）**：該修訂要求接收方接受 JSON 陣列，但本伺服器一律回 `-32600` 並請用戶端一行一個訊息。實作與測試都只走單一物件，這樣錯誤回應的 `id` 對應關係與「一行一個回應」的不變量最簡單；需要批次語意的用戶端請自行拆送。

## 信任邊界與限制

- **不連網**：沒有任何 socket，不呼叫外部服務。
- **不執行外部程式**：不 spawn 子行程，也不把使用者給的內容當程式執行。
- **只有私有暫存目錄會被寫入**：`validate_zone_files` 用 `tempfile.TemporaryDirectory()` 組出 `<tmp>/world-pack.yaml` 與 `<tmp>/zones/zone/...`；成功、驗證失敗、丟錯、呼叫中途收到 `SIGTERM`（伺服器會把它轉成例外，讓 `with` 區塊收尾）都會在呼叫結束時刪除。`SIGKILL` 與斷電沒有辦法保證。
- **路徑規則**：所有路徑都相對於 `--root`。絕對路徑、`..`、NUL、反斜線、`~`、磁碟機代號、超過 512 字元一律拒絕；每一段都不能是符號連結；解析後必須留在 `--root` 內。`templates/` 與規格永遠讀本倉庫。
- **`--root` 就是你的信任宣告**：它底下的東西會被讀進驗證器。從網路下載的世界包，請自己判斷是否信任（與 `kernel/runtime/README.md` 的說明一致）。
- **`audit_pack` 會再確認一次自己審的東西**：稽核前後都要求目標的 realpath 等於它自己的路徑；稽核期間被換成符號連結就丟棄該份報告，不會把 `--root` 外的目錄算成通過。
- **一次只做一件事，而且不能中斷**：伺服器是單執行緒的，呼叫期間不讀 stdin、也不處理 `ping`；`audit_pack` 最多走訪 500 個區域（超過即列為 discovery 錯誤，`--strict` 下就是不通過），耗時與世界包大小成正比。要中斷長時間的驗證，只能送訊號結束行程。
- 已知限制：
  - `validate_zone_files` 上限是 64 個檔案、單檔 256 KiB、總量 768 KiB（比單行上限低，所以總量檢查真的會被觸發）。
  - `content` 與 `structuredContent` 各佔一份時（`get_spec`、`get_template`、`audit_pack` 的報告）單份上限降為 128 KiB，讓整份回傳仍不超過 256 KiB。
  - `validate_zone`／`validate_zone_files` 的 `errors` 最多列出 200 條，第 201 條是「另有 N 個錯誤未列出（共 M 個）」。
  - `nexus_convert` 的 `target_profile` 只接受 `scripts/nexus_convert.py` 目前的三個世界設定檔（schema 的 enum 就是那份清單）。
  - 驗證結果只反映 runtime 目前支援的格式；`boss.md`、`item.md`、`skill.yaml`、`audio.md`、`guild.md` 這些範本還沒有 runtime 層級的驗證，`scaffold_zone` 也不會產生它們。
