# 🔌 `scripts/seed_mcp.py` — MCP 標準接口（離線）

[`ROADMAP.md`](../ROADMAP.md) Phase 1 的「AI Agent 協作標準接口（MCP / JSON Schema）」：任何支援 MCP 的程式碼代理，都能直接讀 The Seed 的規格與範本、在寫入磁碟**之前**驗證新區域，並在同一個 session 裡跑完「寫入 → 驗證 → 修正」迴圈。整個過程不需要網路，也不需要安裝 MCP SDK——只用標準庫與 PyYAML。

## 這是什麼

一個跑在 stdio 上的 JSON-RPC 2.0 伺服器（換行分隔，一行一個訊息），把 `kernel/runtime` 已經有的驗證能力與 `templates/` 的範本暴露成工具。

**驗證邏輯不是另外寫一份。** `validate_zone` 直接呼叫 `kernel/runtime/seed_runtime.py` 的 `load_zone`，`audit_pack` 直接呼叫 `run_audit`，所以 MCP 給代理的錯誤訊息，跟 `python kernel/runtime/seed_runtime.py --audit ...` 印出來的是同一套程式產生的（`audit_pack` 的 `report` 就是那份報告原文，太長時截斷並在開頭註明完整報告的失敗數）。代理不必猜格式，也不必先寫檔才踩到錯誤。

**兩個角色。** 大部分工具是唯讀的：讀規格、讀範本、驗證、稽核。唯一會把**你的內容**寫進磁碟的是 `validate_zone_files`：它把你給的檔案內容組進一個私有的暫存目錄，用同一套嚴格載入器驗證，呼叫結束就刪掉——代理可以「先在記憶體裡改到通過，再落地」。

**驗證的是快照，不是路徑。** `validate_zone` 與 `audit_pack` 會先把要驗的內容複製進同一個私有暫存目錄，再對那份副本跑載入器；複製的每一個位元組都是從已開啟的檔案描述符讀出來的（見下面「信任邊界」），所以「先檢查、後讀取」之間的路徑替換不會讓驗證結果與實際讀到的內容分家。

**快照不會靜默略過 runtime 會拒絕的東西。** runtime 讀取的路徑（`README.md`、`environment.yaml`、`npcs/`、`quests/`、其中的 `*.md`、最近的 `world-pack.yaml`）上若是型別不對的項目（目錄、FIFO、一般檔案冒充目錄……），`validate_zone` 會在快照裡放一個同樣錯誤型別的替身，讓 runtime 自己報出它對原件會報的那則錯誤：對同一份有問題的目錄，`validate_zone` 回傳的 `errors` 與直接跑 runtime 得到的是同一份（測試逐條比對）。尋找 `world-pack.yaml` 時，第一個存在的項目就是答案——就算它不是可用的檔案也一樣，不會往上找到更高層的那份。`audit_pack` 則拒絕含 FIFO、socket、裝置檔的目錄樹（見下），而不是把它們從快照裡悄悄拿掉。

## 啟動

```bash
# --root 是受信任的世界包根目錄（預設：目前目錄）；區域路徑都相對於它
python3 scripts/seed_mcp.py --root .

# 測試（完全離線，會自己起伺服器子行程）
python3 scripts/test_seed_mcp.py
```

需要 Python 3.10+ 與 PyYAML，以及 POSIX 的檔案描述符相對操作：`dir_fd=`（`open`、`stat`）、不跟隨符號連結的 `stat`、對目錄描述符的 `os.scandir()`，與 `O_NOFOLLOW`、`O_NONBLOCK`、`O_DIRECTORY`、`O_NOCTTY`、`O_CLOEXEC` 這五個旗標（Linux 與 macOS 都有）。**伺服器在碰任何檔案之前先檢查這些**：少了任何一項就不啟動——stderr 一行 `seed_mcp: unsupported platform: …`、結束碼 2、stdout 沒有任何輸出——不會退化成較弱的讀取，也不會啟動後才讓個別工具報錯。`--root` 不存在或不是目錄同樣是 stderr 一行加結束碼 2。stdout 只輸出協定訊息，其餘一律走 stderr；伺服器不寫 `.pyc`。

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

每個工具都有 `inputSchema`（JSON Schema，`additionalProperties: false`；沒有必填欄位時就不帶 `required`）與 `outputSchema`。**輸入的問題也是工具結果**：參數缺漏、多出不認得的參數、型別或範圍不對、路徑不合法，都是 `isError: true` 的一般結果，代理可以讀錯誤訊息自己修正。JSON-RPC 錯誤只留給「連工具都叫不出來」的情況：`tools/call` 少了 `name`、`arguments` 不是物件、工具名稱不存在（都是 `-32602`），以及不支援的呼叫形式（`task`，見「協定」）。`structuredContent` 帶著同一份資料的機器可讀版本，`content` 是給人或代理直接讀的文字；兩者描述同一件事，也共同受單次回傳 256 KiB 的上限約束（見下）。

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

### `audit_pack` 的 `exit_status`

沿用 runtime 的約定：

- `0`：通過。
- `1`：有區域不合格，或根本找不到區域。
- `2`：**稽核根本沒跑起來**。包括所有在稽核開始前就失敗的情況：缺少或不合法的 `path`（缺漏、絕對路徑、`..`、型別或長度不對、多出的參數）、目標不存在或不是目錄、目錄樹含符號連結或特殊檔案（FIFO、socket、裝置）、巢狀超過 32 層、快照超過預算。這些失敗的 `report`（與 `error`、`content` 的文字相同）就是失敗原因，不會是空字串。

`ok` 只在 `exit_status` 為 `0` 時是 true。每個失敗酬載的 `exit_status` 預設都是 `2`。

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
5. 寫進磁碟後，用 `validate_zone` 複驗同一組檔案，再用 `audit_pack` 確認整個世界包——`--strict` 下任何區域不合格、或根本找不到區域，都算失敗。伺服器啟動**之後**才寫進 `--root` 的檔案同樣看得到（每個要求都重新讀目錄，見下）。

`scaffold_zone` 產生的區域本身就會通過 `validate_zone_files`（測試會確認這件事），但它是範本等級的起點：文案、數值、`maintainers`、範本內文提到的索引連結都還要換成你自己的內容。旗標名稱由 `zone_id` 決定：`-` 換成 `_`，開頭是數字就補 `z_`，最後接上 `_intro_done`（例：`zone-a` → `zone_a_intro_done`、`0` → `z_0_intro_done`）。NPC 與任務的 id 也會帶上 `zone_id`，避免多個區域撞號。`name`／`en_name` 不接受 `=` 或 `world_flag.<name> = true` 這種字樣：任務內文會被掃描旗標宣告，名稱不該能偷偷多加一個。

## 協定

- 換行分隔的 JSON-RPC 2.0，一行一個物件（批次例外，見下）。
- 方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`。
- **初始化順序**：先送 `initialize`（`protocolVersion`、`capabilities`、`clientInfo.name`／`.version` 都是必填且型別要對，否則 `-32602`），再送 `notifications/initialized`。`ping` 在初始化前就可以用；`tools/list` 與 `tools/call` 在初始化前一律 `-32002`（伺服器未初始化），同一條連線第二次送 `initialize` 回 `-32600`。協商結果保留在 session 裡，下面兩項行為都以它為準。
- `initialize` 支援 `2025-11-25`、`2025-06-18`、`2025-03-26`：用戶端要求的版本在清單裡就照抄，否則回最新支援的版本。能力宣告是 `{"tools": {"listChanged": false}}`（沒有 `tasks`、沒有分頁），`serverInfo.name` 固定為 `the-seed`。
- **批次（隨協商的版本而定）**：`2025-03-26` 要求接收方接受 JSON 批次陣列（Basic §Batching：「MUST support receiving JSON-RPC batches」），所以協商到 `2025-03-26` 的連線可以送一行 JSON 陣列：非空、最多 16 則；逐則處理，回**一個回應陣列**（順序與請求相同；通知、以及用戶端送來的「回應」都沒有答覆，全是這類訊息時什麼都不回，絕不回空陣列）；元素不是物件的，該元素回一則 `-32600`。空陣列一律 `-32600`。`2025-06-18` 起規格移除了批次：協商到 `2025-06-18`／`2025-11-25` 的連線、以及還沒完成協商的連線，收到陣列一律回 `-32600`（一個回應物件，請用戶端一行一個訊息）。`initialize` 本身不能放進批次（`2025-03-26` Lifecycle：MUST NOT；協商之前的批次也一律被拒，協商之後再送一次 `initialize` 則是 `-32600`）。
  **與專案規格（Spec B）的差異。** Spec B 寫「批次陣列：回 `-32600`（不支援）」，同時又要求支援 `2025-03-26`；這兩條在 `2025-03-26` 上互相衝突，無法同時滿足。本實作的取捨：**只在協商到 `2025-03-26` 的連線上**接受批次（滿足該修訂的 MUST），其他情況維持 Spec B 的行為。Spec B 應據此改成「批次：僅 `2025-03-26` 會話接受，其餘 `-32600`」。
- **錯誤回應的 `id`（隨協商的版本而定）**：JSON-RPC 2.0 規定讀不出 id 的錯誤（解析錯誤、無效請求、請求行過長……）回 `"id": null`。`2025-11-25` 的錯誤回應 schema 把 `id` 定為選填（`id?: string | number`；規格寫明「除非是請求格式錯誤而讀不到 ID」才可以沒有），並且明文「ID 不得為 `null`」，嚴格依 schema 驗證的用戶端會拒收 `null`。所以：**協商到 `2025-11-25` 之後，無法確定 id 的錯誤省略 `id` 成員**；協商之前、以及協商到 `2025-06-18`／`2025-03-26` 的連線維持 `"id": null`（那兩個修訂的 schema 規定 `id` 必填且不得為 `null`，沒有任何合乎 schema 的寫法，所以回到 JSON-RPC 本身的規定）。能讀出 id 的錯誤在所有版本都照抄 id。這與 Spec B（一律 `null`）不同，Spec B 應同步修訂；測試對每個版本各驗一次。
- `params` 與 `arguments`：省略代表「沒有參數」，**顯式 `null` 不算省略**，一律 `-32602`。
- `id` 只接受字串或整數（布林、浮點數、物件、陣列一律回 `-32600`；`null` 也回 `-32600`，伺服器自己只在解析錯誤等情況用 `null`〔或依上一條省略〕當 `id`）：用戶端用什麼就照抄回去。JSON-RPC 2.0 本身允許字串、數字與 `null`，本伺服器只接受字串與整數。
- **`tools/list` 沒有分頁**：一次回傳全部工具，不帶 `nextCursor`。因為伺服器從不發出 cursor，帶著 `cursor` 來——不論是字串、空字串、整數、`null` 或其他型別——一律 `-32602`（非字串另外註明「cursor 必須是字串」）；`_meta` 照常接受。
- **任務擴充（`params.task`）不支援**：伺服器不宣告 `tasks` 能力，也不能把工具當任務執行。帶 `task` 的 `tools/call`（內容不論，連 `null` 也算）回 `-32601`，工具不會被執行，更不會當成一般呼叫默默做完。這是刻意的取捨，與規格字面有出入：Tasks §Task Support and Handling 對「沒宣告 `tasks` 能力」的接收端寫的是「MUST 照一般請求處理、忽略 task 欄位」；`-32601` 則是規格對「已宣告能力、但該工具 `execution.taskSupport` 為 `forbidden` 或沒寫」所建議的回應（SHOULD）。本伺服器選擇拒絕，因為它做不到任務語意，靜默回一般結果會讓依賴任務結果的用戶端誤判。合規的用戶端只在伺服器宣告能力之後才加 `task`，所以這個選擇只影響違規的請求。
- 錯誤碼：未知方法 `-32601`（含帶著 `id` 的 `notifications/*`、帶 `task` 的 `tools/call`）、`tools/call` 的封包本身不合法（缺 `name`、`arguments` 不是物件、工具不存在）、`params`／`arguments` 是 `null` 或不是物件、`initialize` 欄位缺漏、`tools/list` 帶 `cursor` 都是 `-32602`；未初始化就呼叫工具 `-32002`；不是合法 JSON `-32700`（`id` 依上面的規則）。
- `-32700` 也擋下那些能解析、但無法原樣寫回 UTF-8 JSON 的請求：未成對的代理對跳脫（`"\ud800"`，成對的會組成一個字元）、`NaN`／`Infinity`／`1e999`、以及深到會把遞迴用盡的嵌套（例如一整行 `[`）。
- **訊息分類**：先判斷是不是「回應」（有 `result` 或 `error`、沒有 `method`），是就忽略——本伺服器不送請求，所以任何回應都沒有意義，`id` 長什麼樣都一樣。再判斷信封（`jsonrpc` 必須是 `"2.0"`、`method` 必須是非空字串），不合格就回 `-32600`（`id` 能回就回，不能回就依上面的規則 `null` 或省略）。合法的通知（沒有 `id`）不回覆；`{}` 這種既不是請求、也不是通知、也不是回應的物件回 `-32600`。
- 單行請求上限 1 MiB（不含行尾換行；`\n` 與 `\r\n` 都算行尾）：超過就回一個錯誤，然後繼續服務（伺服器會先把該行剩下的位元組讀掉，協定不會因此錯位）。
- 單次工具回傳（`content` 加上 `structuredContent` 序列化後）上限 256 KiB：`get_spec`／`get_template`／`audit_pack` 這類同一份文字會出現兩次的結果，兩份一起縮，並附上截斷標記；`structuredContent` 自己就超過上限、又沒辦法安全截斷的封包（例如轉換後的 packet），改成一個有界的工具錯誤。
- 錯誤訊息本身也有界：回顯的輸入最多 200 字元（列出的名稱最多 8 個、每個最多 40 字元，其餘註明「and N more」）、單一錯誤訊息 4 KiB（**以 UTF-8 位元組計**，不是字元數；超過以「…」結尾）、`errors[]` **最多 200 條，最後那條「另有 N 個錯誤未列出（共 M 個）」也算在內**，且全部合計 32 KiB（同樣含那一條）。

## 信任邊界與限制

- **不連網**：沒有任何 socket，不呼叫外部服務。
- **不執行外部程式**：不 spawn 子行程，也不把使用者給的內容當程式執行。
- **只有私有暫存目錄會被寫入**：`validate_zone_files` 用一個私有暫存目錄組出 `<tmp>/world-pack.yaml` 與 `<tmp>/zones/zone/...`；`validate_zone` 與 `audit_pack` 把快照寫進同一個機制開的目錄再驗證。成功、驗證失敗、丟錯、呼叫中途收到 `SIGTERM` 都會在呼叫結束時刪除。暫存目錄建不起來（`TMPDIR` 不可寫）是一般的工具錯誤，不是內部錯誤。**這項保證有範圍**：目錄的建立與刪除這兩段期間，`SIGTERM` 只被記下、等該段結束才生效（所以不會建到一半或刪到一半）；其餘時間收到 `SIGTERM` 會在下一個位元組碼邊界中斷呼叫，由 `finally` 清掉目錄。**不保證**：`SIGKILL`、斷電、作業系統層級的故障；以及檔案系統拒絕刪除的時候（會在 stderr 報告，目錄留在原地）。`SIGINT` 沒有延後機制。
- **路徑規則是靠檔案描述符落實的**，而且「信任的是哪個目錄」在啟動那一刻就定了：
  - `--root` 與本倉庫的 checkout 在啟動時**各開啟一次**（`O_DIRECTORY`；`--root` 本身可以是符號連結，由核心一次解析），用 `fstat()` 確認是目錄，然後伺服器一直握著這兩個描述符，關機時才關。**之後沒有任何要求會再用路徑名稱重開它們**：每個要求對保留的描述符開 `"."`（同一個 inode，但是全新的目錄讀取位置；不用 `dup()`，因為在部分檔案系統〔例如 btrfs〕上，較早開啟的目錄描述符讀不到開啟之後才建立的項目，啟動後才寫進 `--root` 的檔案會憑空消失）。所以啟動後把 `--root` 或它的任何祖先目錄換成符號連結、換成另一個目錄，驗證與稽核仍然只讀原本那個目錄，絕不會走到別處；原目錄被刪掉則會被明確拒絕（`has been removed since the server started`），不會被當成空目錄。
  - 之後每個要求的相對路徑逐段以 `O_NOFOLLOW|O_NONBLOCK`（目錄再加 `O_DIRECTORY`）相對於上層描述符開啟，每個開啟的描述符都用 `fstat()` 與該名稱的 `lstat()` 比對 inode，並且**在讀取任何位元組之前**先在描述符上確認型別。因此：任何一段是符號連結都會被拒、檢查與讀取之間被替換會被抓到；一個在列出之後才被換成 FIFO 的檔案會因為 `O_NONBLOCK` 而立刻開起來、立刻被型別檢查拒絕，不會讓單執行緒的伺服器卡在 `open()`；驗證器讀到的位元組是從這些描述符複製出來的快照，不會有「檢查的是 A、驗證的是 B」。`templates/` 與規格用同一套規則固定在這個 checkout 上；`scripts/nexus_convert.py` 也是經由保留的 checkout 描述符讀出來再載入。
  - 目錄用對描述符的 `os.scandir()` 列舉：**每一個走訪到的項目，在被分類或過濾之前就先計入預算**，所以一個有幾百萬個項目的目錄只會讀到預算為止，不會先整個讀進記憶體；排序只作用在有界的結果上。稽核的目錄樹走訪是迭代的（開著的描述符數等於深度，不是寬度），最多 32 層，超過就是 `exit_status` 2 的錯誤，不會遞迴到 `RecursionError`。
  - 稽核快照遇到符號連結或特殊檔案（FIFO、socket、裝置）一律拒絕、不悄悄略過。這比 runtime 自己的走訪嚴格（runtime 會忽略一個不叫任何它會讀的名字的 FIFO）；目的是「快照不會少掉東西」，不是「與 runtime 一樣寬鬆」。
  - 若暫存目錄（`TMPDIR`）本身落在被稽核的目錄樹裡，走訪時以 **inode 身分**（`st_dev`、`st_ino`）把它排除，所以快照不會複製到它自己；`TMPDIR` 是指向樹內的符號連結也一樣。
  - 這層需要 POSIX 的 descriptor 相對操作，缺少時伺服器不啟動（見「啟動」）。
- **路徑字面規則**：所有路徑都相對於 `--root`。絕對路徑、`..`、NUL、反斜線、`~`、磁碟機代號、超過 512 字元一律拒絕；`templates/` 與規格永遠讀本倉庫。
- **`--root` 就是你的信任宣告**：它底下的東西會被讀進驗證器。從網路下載的世界包，請自行判斷是否信任（與 `kernel/runtime/README.md` 的說明一致）。**runtime 自己的命令列**（`seed_runtime.py --audit`）仍然是「先檢查、後讀取」的兩步驟，`kernel/runtime/README.md`「檔案的檢查與讀取是兩個步驟」那條注意事項對 CLI 仍然成立；只有 MCP 這條路徑額外做了快照。
- **YAML 有額外上限**（MCP 這條路徑才有，CLI 不變）：每個檔案最多 50,000 個節點、嵌套最深 64 層；**anchor 與 alias 一律拒絕**（範本不需要它們，卻最能放大記憶體）；**明確標籤只收 `!!str`、`!!int`、`!!float`、`!!bool`、`!!null`、`!!seq`、`!!map`**，其餘（`!!timestamp`、`!!binary`、`!!set`、`!!omap`、`!!pairs`、自訂標籤）是該檔案的錯誤；字串裡出現非法的 Unicode 純量（未成對的代理對）算該檔案的錯誤。值與標籤不符（`!!int ''`、`!!bool hi`）在 MCP 與 CLI 兩條路徑上都是該檔案的 `does not parse` 錯誤，不是例外。
- **旗標分析有明確預算**（同樣只有 MCP 這條路徑）：每個區域最多 2,000 個世界旗標；20,000 條旗標規則邊（旗標規則加上 NPC `appears_when` 的條目）；`npc_present` 展開成各 NPC 自己的 `appears_when` 要求之後最多 20,000 條依賴邊；前置條件與互斥分析最多 1,000,000 步；跨檔案分析最多列出 200 則問題。分析本身是迭代的（一條幾千個旗標的長鏈不是遞迴深度），互斥對只排序一次、傳遞閉包用位元集合。超過任何一項預算，就是該區域**一則有界的驗證錯誤**，分析在那裡停止；不會是例外、也不會是無界的記憶體。NPC 卡片內文的程式碼圍籬以線性時間掃描（整份檔案都是空行也一樣）。
- **一次只做一件事，而且不能中斷**：伺服器是單執行緒的，呼叫期間不讀 stdin、也不處理 `ping`。`audit_pack` 最多走訪 500 個區域（超過即列為 discovery 錯誤，`--strict` 下就是不通過），快照上限是 20,000 個走訪到的項目、64 MiB、32 層；`validate_zone` 的快照上限是 2,048 個走訪到的項目、8 MiB，單檔 1 MiB。要中斷長時間的驗證就送訊號：`SIGTERM` 會轉成一個不會被 `except` 吃掉的例外，暫存目錄收乾淨後以結束碼 143 離開，不會再多回一個訊息（保證的範圍見上面「只有私有暫存目錄會被寫入」）。
- 已知限制：
  - `validate_zone_files` 上限是 64 個檔案、單檔 256 KiB、總量 2 MiB（含 `world_pack`）。總量 2 MiB 比單行上限 1 MiB 大，所以正常請求打不到它；那是 handler 層的保險，測試直接呼叫 handler 驗證。
  - 批次（僅 `2025-03-26`）最多 16 則；每則的結果各自受 256 KiB 限制，所以一個批次回應最多約 4 MiB。
  - `get_spec`／`get_template` 的文字、`audit_pack` 的報告仍可能被截斷（單份上限 128 KiB 起算，實際依整份回傳的序列化大小調整）。
  - `validate_zone`／`validate_zone_files` 的 `errors` 最多 200 條（含最後一條「另有 N 個錯誤未列出（共 M 個）」），全部合計另有 32 KiB 上限。
  - 回傳的 `zone_id`／`quest_id` 最長 512 字元（更長的值會被截斷，避免單一欄位吃掉整個回傳預算）。
  - 一份驗證裡所有 YAML 檔案的節點總數沒有彙總上限，只有每個檔案各自的 50,000 個；總成本受快照的位元組與項目預算間接約束。
  - `nexus_convert` 的欄位限制與 `nexus/character-conversion.schema.json` 一致：`avatar_id` 符合 `^[a-z0-9_-]{3,40}$`、`display_name` 最多 48 字元、`height_m` 在 0.8–2.6、`combat_level_normalized` 在 1–200、`skills`／`suspended_skills` 為 0–1000 的整數（各自最多 256 項）、`titles` 最多 64 項且每項最多 200 字元。回傳前會再對一次 packet 的必填欄位與 `integrity_hash` 格式，不合格就當工具錯誤。`target_profile` 只接受 `scripts/nexus_convert.py` 目前的三個世界設定檔（schema 的 enum 就是那份清單）。
  - 驗證結果只反映 runtime 目前支援的格式；`boss.md`、`item.md`、`skill.yaml`、`audio.md`、`guild.md` 這些範本還沒有 runtime 層級的驗證，`scaffold_zone` 也不會產生它們。
