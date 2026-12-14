# 🔌 `scripts/seed_mcp.py` — MCP 標準接口（離線）

[`ROADMAP.md`](../ROADMAP.md) Phase 1 的「AI Agent 協作標準接口（MCP / JSON Schema）」：任何支援 MCP 的程式碼代理，都能直接讀 The Seed 的規格與範本、在寫入磁碟**之前**驗證新區域，並在同一個 session 裡跑完「寫入 → 驗證 → 修正」迴圈。整個過程不需要網路，也不需要安裝 MCP SDK——只用標準庫與 PyYAML。

## 這是什麼

一個跑在 stdio 上的 JSON-RPC 2.0 伺服器（換行分隔，一行一個訊息），把 `kernel/runtime` 已經有的驗證能力與 `templates/` 的範本暴露成工具。

**驗證邏輯不是另外寫一份。** `validate_zone` 直接呼叫 `kernel/runtime/seed_runtime.py` 的 `load_zone`，`audit_pack` 直接呼叫 `run_audit`，所以 MCP 給代理的錯誤訊息，跟 `python kernel/runtime/seed_runtime.py --audit ...` 印出來的是同一套程式產生的（`audit_pack` 的 `report` 就是那份報告原文，太長時截斷並在開頭註明完整報告的失敗數）。代理不必猜格式，也不必先寫檔才踩到錯誤。

**兩個角色。** 大部分工具是唯讀的：讀規格、讀範本、驗證、稽核。唯一會把**你的內容**寫進磁碟的是 `validate_zone_files`：它把你給的檔案內容組進一個私有的 `tempfile.TemporaryDirectory()`，用同一套嚴格載入器驗證，呼叫結束就刪掉——代理可以「先在記憶體裡改到通過，再落地」。

**驗證的是快照，不是路徑。** `validate_zone` 與 `audit_pack` 會先把要驗的內容複製進同一個私有暫存目錄，再對那份副本跑載入器；複製的每一個位元組都是從已開啟的檔案描述符讀出來的（見下面「信任邊界」），所以「先檢查、後讀取」之間的路徑替換不會讓驗證結果與實際讀到的內容分家。

## 啟動

```bash
# --root 是受信任的世界包根目錄（預設：目前目錄）；區域路徑都相對於它
python3 scripts/seed_mcp.py --root .

# 測試（完全離線，會自己起伺服器子行程）
python3 scripts/test_seed_mcp.py
```

需要 Python 3.10+ 與 PyYAML，以及 POSIX 的檔案描述符相對操作（`dir_fd=`、`O_NOFOLLOW`；Linux 與 macOS 都有）。在沒有這些操作的平台上，會碰到檔案系統的工具會回報不支援，而不是退化成不安全的讀取。stdout 只輸出協定訊息，其餘一律走 stderr；伺服器不寫 `.pyc`。

## 工具一覽

| 工具 | 用途 | 寫入 |
| :--- | :--- | :--- |
| `list_templates` | 列出 `templates/` 的每個範本（名稱、一行說明、大小） | 否 |
| `get_template {name}` | 取得範本全文；`name` 只能是清單裡的檔名（allowlist，不是路徑） | 否 |
| `get_spec {name}` | 取得規格全文；白名單：`KERNEL_SPEC`、`CORE_MECHANICS_SPEC`、`NEXUS_PROTOCOL`、`RUNTIME_README`、`WORLD_PACK_SCHEMA`、`SENSORY_BUS_SCHEMA`、`COMBAT_PHYSICS_SCHEMA`、`AI_COLLABORATION` | 否 |
| `validate_zone {path}` | 用 runtime 的嚴格載入器驗證 `--root/<path>` 這個區域目錄 | 只寫私有暫存目錄（快照） |
| `validate_zone_files {files, world_pack?}` | 還沒寫檔就能驗證：`{relpath: 內容}` 加選填的 `world-pack.yaml` 內容，寫進暫存目錄後用同一套載入器驗證 | 只寫私有暫存目錄 |
| `audit_pack {path}` | 對 `--root/<path>` 跑 `--audit --strict`，回傳報告與結束碼 | 只寫私有暫存目錄（快照） |
| `nexus_convert {avatar, target_profile}` | 用 `scripts/nexus_convert.py` 的規則轉換角色，回傳含 `integrity_hash` 的 packet | 否 |
| `scaffold_zone {zone_id, name, en_name?}` | 依 `templates/` 產生最小合規區域（回傳內容、不寫檔），本身可以通過 `validate_zone_files` | 否 |

每個工具都有 `inputSchema`（JSON Schema，`additionalProperties: false`；沒有必填欄位時就不帶 `required`）與 `outputSchema`。**輸入的問題也是工具結果**：參數缺漏、多出不認得的參數、型別或範圍不對、路徑不合法，都是 `isError: true` 的一般結果，代理可以讀錯誤訊息自己修正。JSON-RPC 錯誤只留給「連工具都叫不出來」的情況：`tools/call` 少了 `name`、`arguments` 不是物件、工具名稱不存在（都是 `-32602`）。`structuredContent` 帶著同一份資料的機器可讀版本，`content` 是給人或代理直接讀的文字；兩者描述同一件事，也共同受單次回傳 256 KiB 的上限約束（見下）。

`ok: false` 一律對應 `isError: true`：可能是輸入不合法（路徑、檔名、大小、形狀），也可能是驗證真的沒過。`ok: true` 代表這個工具把它該做的事做完了；對 `validate_zone`／`validate_zone_files`／`audit_pack` 而言就是「沒有錯誤」。

`scaffold_zone` 的 `files` 與 `world_pack` 除了在 `structuredContent`，也以一段 `json` 圍籬完整附在 `content[0].text` 裡（整份回傳仍在上限內）——只讀文字內容的用戶端也能直接解析後交給 `validate_zone_files`，不必依賴後續修訂才有的 `structuredContent`。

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

`ok` 為 true 時 `errors` 是空陣列。`validate_zone_files` 的 `files` 只收這幾種 relpath：`README.md`、`environment.yaml`、`npcs/<slug>.md`、`quests/<slug>.md`（slug 為 `[a-z0-9][a-z0-9-]{0,63}`）。`personas/` 目前不在 runtime 的資料格式裡，所以不收——等 runtime 支援再說。Windows 會把 `CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9` 當成裝置名稱（有附檔名也一樣），這些 stem 一律拒絕，以免寫出的檔案在 Windows 上變成裝置而不是檔案；同一條規則也套在 `get_template` 的名稱上。

`audit_pack` 的 `exit_status` 沿用 runtime 的約定：`0` 通過、`1` 有區域不合格或找不到區域、`2` 稽核根本沒跑起來（目標不存在、不是目錄、含符號連結，或快照超過預算）。`ok` 只在 `exit_status` 為 `0` 時是 true。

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

`scaffold_zone` 產生的區域本身就會通過 `validate_zone_files`（測試會確認這件事），但它是範本等級的起點：文案、數值、`maintainers`、範本內文提到的索引連結都還要換成你自己的內容。旗標名稱由 `zone_id` 決定：`-` 換成 `_`，開頭是數字就補 `z_`，最後接上 `_intro_done`（例：`zone-a` → `zone_a_intro_done`、`0` → `z_0_intro_done`）。NPC 與任務的 id 也會帶上 `zone_id`，避免多個區域撞號。`name`／`en_name` 不接受 `=` 或 `world_flag.<name> = true` 這種字樣：任務內文會被掃描旗標宣告，名稱不該能偷偷多加一個。

## 協定

- 換行分隔的 JSON-RPC 2.0，一行一個物件。
- 方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`。
- **初始化順序**：先送 `initialize`（`protocolVersion`、`capabilities`、`clientInfo.name`／`.version` 都是必填且型別要對，否則 `-32602`），再送 `notifications/initialized`。`ping` 在初始化前就可以用；`tools/list` 與 `tools/call` 在初始化前一律 `-32002`（伺服器未初始化），同一條連線第二次送 `initialize` 回 `-32600`。協商結果保留在 session 裡。
- `initialize` 支援 `2025-11-25`、`2025-06-18`、`2025-03-26`：用戶端要求的版本在清單裡就照抄，否則回最新支援的版本。能力宣告是 `{"tools": {"listChanged": false}}`，`serverInfo.name` 固定為 `the-seed`。
- **`2025-03-26` 只支援一部分：批次陣列不收。** 該修訂要求接收方接受 JSON 陣列，但本專案的規格（Spec B）明確要求拒絕批次，實作與測試都只走單一物件——這樣錯誤回應的 `id` 對應關係與「一行一個回應」的不變量最簡單。伺服器仍然協商 `2025-03-26`，其餘方法與欄位都照該修訂；只有批次語意這一項不支援，一律回 `-32600` 並請用戶端一行一個訊息。協商到 `2025-06-18`／`2025-11-25` 時沒有這個差異。
- `params` 與 `arguments`：省略代表「沒有參數」，**顯式 `null` 不算省略**，一律 `-32602`。
- `id` 只接受字串或整數（布林、浮點數、物件、陣列一律回 `-32600`；`null` 也回 `-32600`，伺服器自己只在解析錯誤等情況用 `null` 當 `id`）：用戶端用什麼就照抄回去。JSON-RPC 2.0 本身允許字串、數字與 `null`，本伺服器只接受字串與整數。
- 錯誤碼：未知方法 `-32601`（含帶著 `id` 的 `notifications/*`）、`tools/call` 的封包本身不合法（缺 `name`、`arguments` 不是物件、工具不存在）、`params`／`arguments` 是 `null` 或不是物件、`initialize` 欄位缺漏 `-32602`、未初始化就呼叫工具 `-32002`、不是合法 JSON `-32700`（`id` 為 `null`）。
- `-32700` 也擋下那些能解析、但無法原樣寫回 UTF-8 JSON 的請求：未成對的代理對跳脫（`"\ud800"`，成對的會組成一個字元）、`NaN`／`Infinity`／`1e999`、以及深到會把遞迴用盡的嵌套（例如一整行 `[`）。
- **訊息分類**：先判斷是不是「回應」（有 `result` 或 `error`、沒有 `method`），是就忽略——本伺服器不送請求，所以任何回應都沒有意義，`id` 長什麼樣都一樣。再判斷信封（`jsonrpc` 必須是 `"2.0"`、`method` 必須是非空字串），不合格就回 `-32600`（`id` 能回就回，不能回就 `null`）。合法的通知（沒有 `id`）不回覆；`{}` 這種既不是請求、也不是通知、也不是回應的物件回 `-32600`。
- 單行請求上限 1 MiB（不含行尾換行；`\n` 與 `\r\n` 都算行尾）：超過就回一個錯誤，然後繼續服務（伺服器會先把該行剩下的位元組讀掉，協定不會因此錯位）。
- 單次工具回傳（`content` 加上 `structuredContent` 序列化後）上限 256 KiB：`get_spec`／`get_template`／`audit_pack` 這類同一份文字會出現兩次的結果，兩份一起縮，並附上截斷標記；`structuredContent` 自己就超過上限、又沒辦法安全截斷的封包（例如轉換後的 packet），改成一個有界的工具錯誤。
- 錯誤訊息本身也有界：回顯的輸入最多 200 字元、單一錯誤訊息 4 KiB、`errors[]` 最多 200 條且全部合計 32 KiB，超出就註明還有幾條沒列出。

## 信任邊界與限制

- **不連網**：沒有任何 socket，不呼叫外部服務。
- **不執行外部程式**：不 spawn 子行程，也不把使用者給的內容當程式執行。
- **只有私有暫存目錄會被寫入**：`validate_zone_files` 用 `tempfile.TemporaryDirectory()` 組出 `<tmp>/world-pack.yaml` 與 `<tmp>/zones/zone/...`；`validate_zone` 與 `audit_pack` 把快照寫進同一個機制開的目錄再驗證。成功、驗證失敗、丟錯、呼叫中途收到 `SIGTERM` 都會在呼叫結束時刪除。`SIGKILL` 與斷電沒有辦法保證。
- **路徑規則是靠檔案描述符落實的**：`--root` 以 `O_DIRECTORY|O_NOFOLLOW` 開啟一次，之後每個要求的相對路徑都逐段以 `O_NOFOLLOW`（目錄再加 `O_DIRECTORY`）相對於上層描述符開啟，每個開啟的描述符都用 `fstat()` 與該名稱的 `lstat()` 比對 inode；驗證器讀到的位元組，是從這些描述符複製出來的快照。因此：任何一段是符號連結都會被拒、檢查與讀取之間被替換會被抓到、就算替換得逞也不会被拿去驗證（讀的是已開啟的描述符），也不會有「檢查的是 A、驗證的是 B」。`templates/` 與規格用同一套規則固定在這個 checkout 上。這層需要 POSIX 的 descriptor 相對操作。
- **路徑字面規則**：所有路徑都相對於 `--root`。絕對路徑、`..`、NUL、反斜線、`~`、磁碟機代號、超過 512 字元一律拒絕；`templates/` 與規格永遠讀本倉庫。`--root` 本身在啟動時解析一次（可以是符號連結指向的目錄），之後就以那個描述符為準。
- **`--root` 就是你的信任宣告**：它底下的東西會被讀進驗證器。從網路下載的世界包，請自行判斷是否信任（與 `kernel/runtime/README.md` 的說明一致）。**runtime 自己的命令列**（`seed_runtime.py --audit`）仍然是「先檢查、後讀取」的兩步驟，`kernel/runtime/README.md`「檔案的檢查與讀取是兩個步驟」那條注意事項對 CLI 仍然成立；只有 MCP 這條路徑額外做了快照。
- **YAML 有額外上限**（MCP 這條路徑才有，CLI 不變）：每個檔案最多 50,000 個節點、嵌套最深 64 層；**anchor 與 alias 一律拒絕**（範本不需要它們，卻最能放大記憶體）；字串裡出現非法的 Unicode 純量（未成對的代理對）算該檔案的錯誤。驗證另外限制每個區域最多 2,000 個世界旗標與 20,000 條旗標規則邊，超過就回報成該區域的錯誤，不會讓前置條件分析變成平方級工作。
- **一次只做一件事，而且不能中斷**：伺服器是單執行緒的，呼叫期間不讀 stdin、也不處理 `ping`。`audit_pack` 最多走訪 500 個區域（超過即列為 discovery 錯誤，`--strict` 下就是不通過），快照上限是 20,000 個項目、64 MiB；`validate_zone` 的快照上限是 2,048 個項目、8 MiB，單檔 1 MiB。要中斷長時間的驗證就送訊號：`SIGTERM` 會轉成一個不會被 `except` 吃掉的例外，暫存目錄收乾淨後以結束碼 143 離開，不會再多回一個訊息。
- 已知限制：
  - `validate_zone_files` 上限是 64 個檔案、單檔 256 KiB、總量 2 MiB（含 `world_pack`）。總量 2 MiB 比單行上限 1 MiB 大，所以正常請求打不到它；那是 handler 層的保險，測試直接呼叫 handler 驗證。
  - `get_spec`／`get_template` 的文字、`audit_pack` 的報告仍可能被截斷（單份上限 128 KiB 起算，實際依整份回傳的序列化大小調整）。
  - `validate_zone`／`validate_zone_files` 的 `errors` 最多列出 200 條，最後一條是「另有 N 個錯誤未列出（共 M 個）」，全部合計另有 32 KiB 上限。
  - 回傳的 `zone_id`／`quest_id` 最長 512 字元（更長的值會被截斷，避免單一欄位吃掉整個回傳預算）。
  - `nexus_convert` 的欄位限制與 `nexus/character-conversion.schema.json` 一致：`avatar_id` 符合 `^[a-z0-9_-]{3,40}$`、`display_name` 最多 48 字元、`height_m` 在 0.8–2.6、`combat_level_normalized` 在 1–200、`skills`／`suspended_skills` 為 0–1000 的整數（各自最多 256 項）、`titles` 最多 64 項且每項最多 200 字元。回傳前會再對一次 packet 的必填欄位與 `integrity_hash` 格式，不合格就當工具錯誤。`target_profile` 只接受 `scripts/nexus_convert.py` 目前的三個世界設定檔（schema 的 enum 就是那份清單）。
  - 驗證結果只反映 runtime 目前支援的格式；`boss.md`、`item.md`、`skill.yaml`、`audio.md`、`guild.md` 這些範本還沒有 runtime 層級的驗證，`scaffold_zone` 也不會產生它們。
