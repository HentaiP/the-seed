# 🔌 `scripts/seed_mcp.py` — MCP 標準接口（離線）

[`ROADMAP.md`](../ROADMAP.md) Phase 1 的「AI Agent 協作標準接口（MCP / JSON Schema）」：任何支援 MCP 的程式碼代理，都能直接讀 The Seed 的規格與範本、在寫入磁碟**之前**驗證新區域，並在同一個 session 裡跑完「寫入 → 驗證 → 修正」迴圈。整個過程不需要網路，也不需要安裝 MCP SDK——只用標準庫、PyYAML 與 markdown-it-py。

**目錄**

- [這是什麼](#這是什麼)
- [啟動](#啟動)
- [工具一覽](#工具一覽)
- [用戶端設定](#用戶端設定)
- [寫入 → 驗證 → 修正](#寫入--驗證--修正)
- [協定](#協定)
- [信任邊界與限制](#信任邊界與限制)
  - [驗證預算與診斷](#驗證預算與診斷)
  - [已知限制](#已知限制)

## 這是什麼

一個跑在 stdio 上的 JSON-RPC 2.0 伺服器（換行分隔，一行一個訊息），把 `kernel/runtime` 已經有的驗證能力與 `templates/` 的範本暴露成工具。

**程式碼在哪裡。** 伺服器是 SDK 的 `theseed.mcp`（`sdk/python/theseed-mcp`）：工具本身在 `theseed.mcp.tools`，不含傳輸層；JSON-RPC 與行程訊號在 `theseed.mcp.stdio`。

`scripts/seed_mcp.py` 是它的命令列入口，從 checkout 直接執行、不必安裝；裝好 SDK 之後，`seed-mcp` 是同一個指令、回同樣的訊息。

**驗證邏輯不是另外寫一份。** `validate_zone` 直接呼叫 `theseed.pack` 的 `load_zone_at`（`kernel/runtime/seed_runtime.py --zone` 用的就是它），`audit_pack` 呼叫同一個套件的 `run_audit_report`（`--audit` 的報告就是它組出來的），所以 MCP 給代理的錯誤訊息，跟下面指令印出來的是同一套程式產生的（`audit_pack` 的 `report` 就是那份報告原文，太長時截斷並在開頭註明完整報告的失敗數）。

```bash
python kernel/runtime/seed_runtime.py --audit ...
```

代理不必猜格式，也不必先寫檔才踩到錯誤。

**兩個角色。** 大部分工具是唯讀的：讀規格、讀範本、驗證、稽核。唯一會把**你的內容**寫進磁碟的是 `validate_zone_files`：它把你給的檔案內容組進一個私有的暫存目錄，用同一套嚴格載入器驗證，呼叫結束就刪掉——代理可以「先在記憶體裡改到通過，再落地」。

**讀檔的安全層只有一套，在 runtime 裡。** 伺服器沒有自己的讀檔程式：`validate_zone` 與 `audit_pack` 直接對 `--root` 底下的真實目錄樹跑載入器。

`--root` 在啟動時開啟一次、之後一直握著，runtime 從這個已開啟的根目錄一層一層往下以 `O_NOFOLLOW` 開檔（任何一段是符號連結都拒絕；檢查與讀取之間被換成連結，開檔時就失敗），開完用 `fstat()` 確認是一般檔案才讀，讀的位元組有上限，目錄用對描述符的 `os.scandir()` 惰性列舉。

伺服器傳進去的 `ValidationLimits` 管的是同一層的預算：走訪的項目數、讀取的位元組、目錄深度、YAML 工作量、診斷條數與報告大小，用完就是一則有界的錯誤，不是例外。命令列的 `--audit`／`--zone` 用的是同一份讀檔程式，也傳入同一份預設預算。

**型別不對的項目，報的就是 runtime 的錯。** runtime 讀取的路徑（`README.md`、`environment.yaml`、`npcs/`、`quests/`、其中的 `*.md`、最近的 `world-pack.yaml`）上若是型別不對的項目（目錄、FIFO、一般檔案冒充目錄……），`validate_zone` 回傳的就是 runtime 對那份目錄報的那則錯誤：對同一份有問題的目錄，`validate_zone` 回傳的 `errors` 與直接跑 runtime 得到的是同一份（測試逐條比對）。

尋找 `world-pack.yaml` 時，第一個存在的項目就是答案——就算它不是可用的檔案也一樣，不會往上找到更高層的那份。

FIFO 不會讓單執行緒的伺服器卡在 `open()`：開檔帶 `O_NONBLOCK`，型別在讀任何位元組之前就確認。

**稽核的走訪與 runtime 的 `--audit` 是同一個走訪。** `audit_pack` 走訪整棵樹，每個項目在被分類之前就先計入項目預算，最深 32 層；連結（符號連結、Windows 的 junction 等任何 reparse point）一律不跟隨、也不解析它指向哪裡，而且每一個都會在報告的 discovery 區塊點名（否則它底下的區域會悄悄沒被稽核）；素材（模型、音訊、貼圖）只列出、不打開，所以不計入讀取的位元組，也不受單檔 1 MiB 限制——runtime 也不看它們。

目標路徑（`path`）在 `--root` 之下不能經過任何符號連結。

## 啟動

```bash
# --root 是受信任的世界包根目錄（預設：目前目錄）；區域路徑都相對於它
python3 scripts/seed_mcp.py --root .

# 裝好 SDK 之後（sdk/python/dev-install.sh）是同一個指令
seed-mcp --root .

# 不是從 checkout 安裝的 seed-mcp：用 --checkout 指定要提供範本與規格的 checkout（the-seed 的 clone）
seed-mcp --root ./my-pack --checkout ~/the-seed

# 測試（完全離線，會自己起伺服器子行程）
python3 scripts/test_seed_mcp.py
```

需要 Python 3.11+、PyYAML 與 markdown-it-py 4.3 以上（`pip install pyyaml "markdown-it-py>=4.3,<5"`）。

- Linux 與 macOS 用 POSIX 的檔案描述符相對操作：`dir_fd=`（`open`、`stat`、`mkdir`、`unlink`、`rmdir`——runtime 讀世界包、伺服器建立與清除私有暫存目錄都靠它）、不跟隨符號連結的 `stat`、對目錄描述符的 `os.scandir()`，與 `O_NOFOLLOW`、`O_NONBLOCK`、`O_DIRECTORY`、`O_NOCTTY`、`O_CLOEXEC` 這五個旗標。
- Windows 用 `theseed.fs` 的 **windows 後端**：根目錄以 handle 開啟一次，其下每一層都相對於上一層的 handle 開啟（`NtCreateFile` 的 `RootDirectory`），開的是 reparse point 本身而不是它指向的地方，符號連結、junction、掛載點等任何 reparse point 一律拒收；名稱照 Windows 的規則檢查（`CON`、`NUL.md` 這類裝置名、`:` 的替代資料流、結尾的點或空白都拒收）。
- **伺服器在碰任何檔案之前先檢查平台**：兩種都沒有的平台就不啟動——stderr 一行 `seed_mcp: unsupported platform: …`、結束碼 2、stdout 沒有任何輸出——不會退化成較弱的讀取，也不會啟動後才讓個別工具報錯。
- `--root` 不存在或不是目錄同樣是 stderr 一行加結束碼 2。

stdout 只輸出協定訊息，其餘一律走 stderr；伺服器不寫 `.pyc`。

## 工具一覽

| 工具 | 用途 | 寫入 |
| :--- | :--- | :--- |
| `list_templates` | 列出 `templates/` 的每個範本（名稱、一行說明、大小；`.` 開頭的檔案不算範本，讀不了的檔案列為 `(unreadable: …)`，不會讓整份清單失敗） | 否 |
| `get_template {name}` | 取得範本全文；`name` 只能是清單裡的檔名（allowlist，不是路徑） | 否 |
| `get_spec {name}` | 取得規格全文；白名單：`KERNEL_SPEC`、`CORE_MECHANICS_SPEC`、`NEXUS_PROTOCOL`、`RUNTIME_README`、`WORLD_PACK_SCHEMA`、`SENSORY_BUS_SCHEMA`、`COMBAT_PHYSICS_SCHEMA`、`AI_COLLABORATION` | 否 |
| `validate_zone {path}` | 用 runtime 的嚴格載入器驗證 `--root/<path>` 這個區域目錄 | 否 |
| `validate_zone_files {files, world_pack?}` | 還沒寫檔就能驗證：`{relpath: 內容}` 加選填的 `world-pack.yaml` 內容，寫進暫存目錄後用同一套載入器驗證 | 只寫私有暫存目錄 |
| `audit_pack {path}` | 對 `--root/<path>` 跑 `--audit --strict`（含世界包 `conversion_profile` 的檢查），回傳報告與結束碼 | 否 |
| `nexus_convert {avatar, target_profile}` | 舊版 v1 轉換器（`theseed.nexus`；`scripts/nexus_convert.py` 是它的命令列）轉換角色，回傳含 `integrity_hash` 的 v1 packet（未簽章；簽章的 v2 交換用 `seed nexus export／import`，見 `nexus/NEXUS_PROTOCOL.md`） | 否 |
| `scaffold_zone {zone_id, name, en_name?}` | 依 `templates/` 產生最小合規區域（回傳內容、不寫檔），本身可以通過 `validate_zone_files` | 否 |

每個工具都有 `inputSchema`（JSON Schema，`additionalProperties: false`；沒有必填欄位時就不帶 `required`）與 `outputSchema`。每個輸入欄位都附 `description`，伺服器實際檢查的規則也寫在 schema 裡（例如 `validate_zone_files.files` 的 `propertyNames` 是允許的 relpath 樣式、值有 `maxLength`），代理不必靠試錯。

**輸入的問題也是工具結果**：參數缺漏、多出不認得的參數、型別或範圍不對、路徑不合法，都是 `isError: true` 的一般結果，代理可以讀錯誤訊息自己修正。

JSON-RPC 錯誤只留給「連工具都叫不出來」的情況：`tools/call` 少了 `name`、`arguments` 不是物件、工具名稱不存在（都是 `-32602`）。

`structuredContent` 帶著同一份資料的機器可讀版本，`content` 是給人或代理直接讀的文字；兩者描述同一件事，也共同受單次回傳 256 KiB 的上限約束（見下）。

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

文字摘要會把區名、檔名、識別字和診斷訊息裡的換行、終端控制碼、雙向控制字元顯示成 `\n`、`\x1b`、`\u202e` 等可見文字。程式要比對識別字，請讀 `structuredContent`，不要從摘要還原。

`ok` 為 true 時 `errors` 是空陣列。錯誤在**產生的當下**就有上限，不是事後才截：

- 一個映射最多逐一列出 10 個未知鍵（其餘併成一行「N more unknown keys are not listed」並照實計數）。
- 一個檔案最多留 50 則。
- 一個區域最多留 500 則。
- `errors[]` 再套回傳上限（200 條，最後一條是「另有 N 個錯誤未列出（共 M 個）」，M 是**真正的**錯誤總數，不是留下來的條數）。

文字結果的標題同樣寫真正的總數：錯誤超過列出的條數時是「✗ 路徑：1000 個錯誤（僅列出前 199 個）」，沒有被省略時不加括號。

`validate_zone_files` 的 `files` 只收這幾種 relpath：`README.md`、`environment.yaml`、`npcs/<slug>.md`、`quests/<slug>.md`（slug 為 `[a-z0-9][a-z0-9-]{0,63}`）。

`personas/` 不收：runtime 會讀區域的 `personas/`，但這個工具刻意只收上列幾種檔案，人格檔不經由它上傳；要驗證含人格檔的區域，把區域放在 `--root` 底下，用 `validate_zone`（或 `audit_pack`）驗證，`personas/` 會跟其他檔案一起讀。

Windows 會把 `CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9` 當成裝置名稱（有附檔名也一樣），這些 stem 一律拒絕，以免寫出的檔案在 Windows 上變成裝置而不是檔案；同一條規則也套在 `get_template` 的名稱上。

### `audit_pack` 的 `exit_status`

沿用 runtime 的約定：

- `0`：通過。
- `1`：有區域不合格，或根本找不到區域。
- `2`：**稽核根本沒跑起來**。包括所有在稽核開始前就失敗的情況：缺少或不合法的 `path`（缺漏、絕對路徑、`..`、型別或長度不對、多出的參數）、目標不存在或不是目錄、目標路徑經過符號連結、巢狀超過 32 層、找區域時走訪的項目超過預算。這些失敗的 `report`（與 `error`、`content` 的文字相同）就是失敗原因，不會是空字串。

`ok` 只在 `exit_status` 為 `0` 時是 true。每個失敗酬載的 `exit_status` 預設都是 `2`。

**報告是邊跑邊累積、有位元組上限的**（runtime 端 256 KiB）：區域一個接一個處理，每個區塊的行加進報告；到上限就不再加行，只繼續計數，結尾補一行說明有哪些沒列出以及完整的失敗區塊數與錯誤總數。

MCP 端再依**最後序列化的大小**決定要不要截斷（`content[0].text` 與 `structuredContent.report` 是同一份文字，文字裡的換行在 JSON 裡是兩個位元組，所以 114 KB 的文字也可能超過 256 KiB）：只要被截過（runtime 或 MCP 任一層），兩份文字的**第一行**都是「（報告已截斷；完整報告共 N 個失敗區塊）」，N 取自 runtime 的計數器，不是剩下的行數。

同一個共用的 `world-pack.yaml` 只解析一次（每個區域仍各自列出它的錯誤）；整個稽核共用一份 YAML 工作預算（見下），用完就在該區域停下、其餘區域標為「未驗證」，算失敗。

## 用戶端設定

把這段放進支援 MCP 的用戶端設定（`command` 換成你環境裡的 Python 3.11+ 直譯器，`--root` 指向世界包根目錄）：

```json
{"mcpServers": {"the-seed": {"command": "python3", "args": ["scripts/seed_mcp.py", "--root", "."]}}}
```

Windows 上通常沒有 `python3` 這個指令：用 Python 啟動器 `py`（`"command": "py", "args": ["-3.11", "scripts\\seed_mcp.py", "--root", "."]`），或直接寫直譯器的完整路徑。

`--root` 的相對路徑以啟動時的工作目錄為準。要驗證別的倉庫裡的世界包，把 `--root` 指到那個倉庫；`templates/` 與規格仍然讀本倉庫（`scripts/seed_mcp.py` 所在的 checkout），不受 `--root` 影響。

安裝後的 `seed-mcp` 讀的是 SDK 所在的 checkout（以 `sdk/python/dev-install.sh` 的 editable 模式安裝時就是這個倉庫）；不是從 checkout 安裝的話，用 `--checkout <目錄>` 指定一個 the-seed 的 clone（放著 `templates/` 與 `kernel/` 的那個目錄），它和 `--root` 一樣在啟動時開啟一次、之後一直握著。

範本與規格不隨套件安裝（只有一份來源：checkout）。沒有 checkout 也沒給 `--checkout` 時，伺服器在 stderr 印一行說明（點名 `--checkout`）後以結束碼 2 退出。

## 寫入 → 驗證 → 修正

1. `get_spec {name: "RUNTIME_README"}` 讀「資料格式」，`get_template` 讀要抄的形狀。
2. `scaffold_zone` 取得起點：回傳的 `files` 加上 `world_pack`。
3. 直接改 `files`（不必先寫檔），整包交給 `validate_zone_files`。
4. 依 `errors` 修正，重複到 `ok: true`。
5. 寫進磁碟後，用 `validate_zone` 複驗同一組檔案，再用 `audit_pack` 確認整個世界包——`--strict` 下任何區域不合格、或根本找不到區域，都算失敗。伺服器啟動**之後**才寫進 `--root` 的檔案同樣看得到（每個要求都重新讀目錄，見下）。

`scaffold_zone` 產生的區域本身就會通過 `validate_zone_files`（測試會確認這件事），但它是範本等級的起點：文案、數值、`maintainers`、範本內文提到的索引連結都還要換成你自己的內容。

- 旗標名稱由 `zone_id` 決定：`-` 換成 `_`，開頭是數字就補 `z_`，最後接上 `_intro_done`（例：`zone-a` → `zone_a_intro_done`、`0` → `z_0_intro_done`）。
- 範本裡以註解示範的選填欄位（`cycles`、`aliases`、`appears_when`、`flag_rules`）會一起帶過來，其中提到範本範例旗標的地方也換成這個旗標名稱，取消註解之後照樣通過驗證。
- NPC 與任務的 id 也會帶上 `zone_id`，避免多個區域撞號。
- `name`／`en_name` 不接受 `=` 或 `world_flag.<name> = true` 這種字樣：任務內文會被掃描旗標宣告，名稱不該能偷偷多加一個。

## 協定

### 初始化與方法

- 換行分隔的 JSON-RPC 2.0，一行一個物件（批次例外，見下）。
- 方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`。
- **初始化順序**：先送 `initialize`（`protocolVersion`、`capabilities`、`clientInfo.name`／`.version` 都是必填且型別要對，否則 `-32602`），再送 `notifications/initialized`。`ping` 在初始化前就可以用；`tools/list` 與 `tools/call` 在初始化前一律 `-32002`（伺服器未初始化），同一條連線第二次送 `initialize` 回 `-32600`。協商結果保留在 session 裡，下面兩項行為都以它為準。
- `initialize` 支援 `2025-11-25`、`2025-06-18`、`2025-03-26`：用戶端要求的版本在清單裡就照抄，否則回最新支援的版本。能力宣告是 `{"tools": {"listChanged": false}}`（沒有 `tasks`、沒有分頁），`serverInfo.name` 固定為 `the-seed`。

### 批次（隨協商的版本而定）

`2025-03-26` 要求接收方接受 JSON 批次陣列（Basic §Batching：「MUST support receiving JSON-RPC batches」），所以協商到 `2025-03-26` 的連線可以送一行 JSON 陣列：

- 非空。
- **逐則獨立處理**（JSON-RPC §6），回**一個回應陣列**（順序與請求相同；通知、以及用戶端送來的「回應」都沒有答覆，全是這類訊息時什麼都不回，絕不回空陣列）。

每一則各自分類、各自回答：

- 元素不是物件的，該元素回一則 `-32600`。
- 元素含有未成對的代理對或不是有限數字的數值（整行仍是合法 JSON，只是寫不回 UTF-8 JSON）的，該元素回 `-32700`——id 讀得出來就照抄（id 本身就是壞的才是 `null`），通知與回應則依然不回。
- **一個壞掉的元素不會讓其他元素的答覆跟著作廢**。

上限是對**工作量**的上限，不是對整行的：每個批次最多執行 16 個請求（通知與回應不計入），第 17 個起的請求不執行，各回一則 `-32600`（id 照抄，訊息裡註明上限），所以 17 則通知的批次什麼都不回，16 個 `ping` 加一個壞元素則得到 16 則結果與 1 則錯誤。

另有兩個上限讓回答與工作量相稱：

- 一個批次最多 1,024 個元素，超過就整批只回一則 `-32600`（`id` 為 `null`，一則都不執行）——否則 1 MiB 的一行能塞進幾十萬個小元素、各換一則錯誤。
- 回答在產生的當下就照編碼後的大小累計，會超過 `MAX_BATCH_RESPONSE_BYTES`（16 則結果各 256 KiB，再加 1 MiB 給其他元素的錯誤）的那一刻，整批改回一則有界的 `-32600`，不會先組出那麼大的陣列。

空陣列一律 `-32600`。

`2025-06-18` 起規格移除了批次：協商到 `2025-06-18`／`2025-11-25` 的連線、以及還沒完成協商的連線，收到陣列一律回 `-32600`（一個回應物件，請用戶端一行一個訊息）。

`initialize` 本身不能放進批次（`2025-03-26` Lifecycle：MUST NOT；協商之前的批次也一律被拒，協商之後再送一次 `initialize` 則是 `-32600`）。

**與專案規格（Spec B）的差異。** Spec B 寫「批次陣列：回 `-32600`（不支援）」，同時又要求支援 `2025-03-26`；這兩條在 `2025-03-26` 上互相衝突，無法同時滿足。本實作的取捨：**只在協商到 `2025-03-26` 的連線上**接受批次（滿足該修訂的 MUST），其他情況維持 Spec B 的行為。Spec B 應據此改成「批次：僅 `2025-03-26` 會話接受，其餘 `-32600`」。

### 錯誤回應的 `id`（隨協商的版本而定）

JSON-RPC 2.0 規定讀不出 id 的錯誤（解析錯誤、無效請求、請求行過長……）回 `"id": null`。`2025-11-25` 的錯誤回應 schema 把 `id` 定為選填（`id?: string | number`；規格寫明「除非是請求格式錯誤而讀不到 ID」才可以沒有），並且明文「ID 不得為 `null`」，嚴格依 schema 驗證的用戶端會拒收 `null`。

所以：

- **協商到 `2025-11-25` 之後，無法確定 id 的錯誤省略 `id` 成員**。
- 協商之前、以及協商到 `2025-06-18`／`2025-03-26` 的連線維持 `"id": null`（那兩個修訂的 schema 規定 `id` 必填且不得為 `null`，沒有任何合乎 schema 的寫法，所以回到 JSON-RPC 本身的規定）。
- 能讀出 id 的錯誤在所有版本都照抄 id。

這與 Spec B（一律 `null`）不同，Spec B 應同步修訂；測試對每個版本各驗一次。

### 參數、訊息分類與錯誤碼

- `params` 與 `arguments`：省略代表「沒有參數」，**顯式 `null` 不算省略**，一律 `-32602`。
- `id` 只接受字串或整數（布林、浮點數、物件、陣列一律回 `-32600`；`null` 也回 `-32600`，伺服器自己只在解析錯誤等情況用 `null`〔或依上一條省略〕當 `id`）：用戶端用什麼就照抄回去。JSON-RPC 2.0 本身允許字串、數字與 `null`，本伺服器只接受字串與整數。
- **`tools/list` 沒有分頁**：一次回傳全部工具，不帶 `nextCursor`。因為伺服器從不發出 cursor，帶著 `cursor` 來——不論是字串、空字串、整數、`null` 或其他型別——一律 `-32602`（非字串另外註明「cursor 必須是字串」）；`_meta` 照常接受。
- **任務擴充（`params.task`）被忽略**：伺服器不宣告 `tasks` 能力，所以依 `2025-11-25` Tasks §Task Support and Handling，帶 `task` 的 `tools/call` **MUST 照一般請求處理、忽略 task 欄位**：
  - 工具照常執行**一次**，回的是一般的工具結果（沒有 task 物件）。
  - `task` 的內容不論（物件、`null` 或別的型別）都不影響，工具名稱不存在、`arguments` 不合法等其他錯誤也照舊。（「`-32601` 加上不執行」是規格對「已宣告能力、但該工具 `execution.taskSupport` 為 `forbidden` 或沒寫」建議的回應，本伺服器沒有宣告能力，不適用。）
- 錯誤碼：
  - 未知方法 `-32601`（含帶著 `id` 的 `notifications/*`）。
  - `tools/call` 的封包本身不合法（缺 `name`、`arguments` 不是物件、工具不存在）、`params`／`arguments` 是 `null` 或不是物件、`initialize` 欄位缺漏、`tools/list` 帶 `cursor` 都是 `-32602`。
  - 未初始化就呼叫工具 `-32002`。
  - 不是合法 JSON `-32700`（`id` 依上面的規則）。
- `-32700` 也擋下那些能解析、但無法原樣寫回 UTF-8 JSON 的請求：未成對的代理對跳脫（`"\ud800"`，成對的會組成一個字元）、`NaN`／`Infinity`／`1e999`、以及深到會把遞迴用盡的嵌套（例如一整行 `[`）。能認出是「通知」（沒有 `id`）的訊息即使含有這些也**不回答**（JSON-RPC §4.1：通知永遠沒有回應），認出是「回應」的照樣忽略，是請求的則回 `-32700` 並在 id 本身沒問題時照抄 id。
- **訊息分類**：
  - 先判斷是不是「回應」（有 `result` 或 `error`、沒有 `method`），是就忽略——本伺服器不送請求，所以任何回應都沒有意義，`id` 長什麼樣都一樣。
  - 再判斷信封（`jsonrpc` 必須是 `"2.0"`、`method` 必須是非空字串），不合格就回 `-32600`（`id` 能回就回，不能回就依上面的規則 `null` 或省略）。
  - 合法的通知（沒有 `id`）不回覆。
  - `{}` 這種既不是請求、也不是通知、也不是回應的物件回 `-32600`。

### 訊息與回傳上限

- 單行請求上限 1 MiB（不含行尾換行；`\n` 與 `\r\n` 都算行尾）：超過就回一個錯誤，然後繼續服務（伺服器會先把該行剩下的位元組讀掉，協定不會因此錯位）。
- 單次工具回傳（`content` 加上 `structuredContent` 序列化後）上限 256 KiB：
  - `get_spec`／`get_template`／`audit_pack` 這類同一份文字會出現兩次的結果，兩份一起縮，並附上截斷標記。
  - `structuredContent` 自己就超過上限、又沒辦法安全截斷的封包（例如轉換後的 packet），改成一個有界的工具錯誤。
- 錯誤訊息本身也有界：
  - 回顯的輸入最多 200 字元（列出的名稱最多 8 個、每個最多 40 字元，其餘註明「and N more」）。
  - 單一錯誤訊息 4 KiB（**以 UTF-8 位元組計**，不是字元數；超過以「…」結尾）。
  - `errors[]` **最多 200 條，最後那條「另有 N 個錯誤未列出（共 M 個）」也算在內**，且全部合計 32 KiB（同樣含那一條）。

## 信任邊界與限制

- **不連網**：沒有任何 socket，不呼叫外部服務。
- **不執行外部程式**：不 spawn 子行程，也不把使用者給的內容當程式執行。

### 只有私有暫存目錄會被寫入

只有 `validate_zone_files` 會寫：它用一個私有暫存目錄組出 `<tmp>/world-pack.yaml` 與 `<tmp>/zones/zone/...`，runtime 就在那裡驗證；其餘工具不寫任何東西。

成功、驗證失敗、丟錯、呼叫中途收到 `SIGTERM`、`SIGHUP`（終端機或父行程關閉時送的）或 `SIGINT`（Ctrl+C；Windows 上另有 Ctrl+Break）都會在呼叫結束時刪除。

Windows 的已知限制：伺服器閒置、正在等下一行時，Ctrl+Break 要等下一行進來或輸入關閉才生效。要結束它，關閉它的標準輸入（立即以 0 結束）或直接終止行程，MCP 客戶端用的就是這兩種。

暫存目錄建不起來（`TMPDIR` 不存在、不可寫、不受信任，見下）是一般的工具錯誤，不是內部錯誤；建好之後才出的問題（寫入時磁碟滿或開啟的檔案太多、呼叫中目錄被移走或換掉、讀回時打不開）也一樣：呼叫端只收到同一則固定的「暫存目錄不可用」訊息，不含主機路徑，發生了什麼只寫在伺服器的 stderr，目錄照樣清掉。

**這項保證有範圍**：目錄的建立與刪除這兩段期間，`SIGTERM`、`SIGHUP` 與 `SIGINT` 只被記下、等該段結束才生效（所以不會建到一半或刪到一半）；落在「刪除段開始前」那一瞬間的也一樣，伺服器接住後仍照常進入受保護段、刪完才把它再拋出；其餘時間收到會在下一個位元組碼邊界中斷呼叫，由 `finally` 清掉目錄。

**不保證**：`SIGKILL`、斷電、作業系統層級的故障；以及檔案系統拒絕刪除的時候（會在 stderr 報告，目錄留在原地）。

`SIGINT` 跟另外兩個一樣延後，結束碼 130；啟動時就被設成忽略的任何一個（背景工作的 `SIGINT`、`nohup` 的 `SIGHUP`、自己處理 Ctrl+C 的上層程式），伺服器都繼續忽略。

- **暫存目錄的位置是明確選出來、而且要受信任的。** `TMPDIR` 有設（非空字串）就**只**用它：必須是絕對路徑，沒有「退而求其次」——設錯了就是一則工具錯誤——給呼叫端的是同一則固定的「暫存目錄不可用」訊息，不含主機路徑；點名 `TMPDIR` 與原因的完整診斷（有界）寫在伺服器的 stderr 給操作者——不會悄悄改用別處。
  - 沒設（或空字串）才依序試 `/tmp`、`/var/tmp`、`/usr/tmp`。**絕不會用目前工作目錄**（Python 的 `tempfile` 在所有候選都失敗時最後會退到那裡，所以本伺服器不用它）。
  - 選到的目錄只開啟一次（符號連結由核心一次解析）並釘住，而且必須是「別人改不了裡面的項目」的目錄：擁有者是伺服器的使用者或 root，並且群組與其他人都不可寫——有 sticky 位元的除外（`/tmp` 就是這樣）；群組可寫的一律不接受，伺服器自己的群組也一樣（看不出那個群組是不是只有自己，同群組的其他人可以在項目剛建立、還沒打開的那一刻把它換掉）。
  - 不合格同樣是工具錯誤，哪個目錄、為什麼不行只寫在操作者的 stderr。

- **Windows 上**：`TMPDIR` 有設就只用它，沒設就用使用者自己的 `TEMP`（再來 `TMP`）；暫存目錄建立時就帶一份只給目前使用者完整權限的受保護 DACL（相當於 0700），以 handle 釘住，底下的目錄與檔案都相對於 handle 以「不得已存在」的方式建立，runtime 也經由同一個 handle 讀回；清除經由 handle，最後刪掉目錄本身——就算它已被改名搬走。底下還有開著的 handle 時，Windows 本身就不允許把這個目錄或它的祖先改名。

- **寫入、讀回與清除都相對於釘住的描述符，不經路徑。** 暫存目錄本身（隨機名稱、模式 0700）與其父目錄都只在建立時開啟一次；底下每個目錄用 `mkdir(dir_fd=)` 建立、每個檔案用 `O_CREAT|O_EXCL|O_NOFOLLOW` 相對於上層描述符建立（名稱已存在、或是符號連結，一律失敗，不會被沿用或跟隨），內容經由 `os.fdopen` 在**剛建立的那個描述符**上寫出。所以呼叫進行中有人把暫存目錄、或它的任何祖先目錄改名、換成符號連結，寫入仍然落在原本那個目錄裡，不會被導到別處。
  - runtime 讀回時同樣不經路徑：`scratch.root()` 給它一個釘在暫存目錄描述符上的根（`PackRoot`），驗證時每個檔案都從這個描述符出發、逐段以 `O_NOFOLLOW` 往下開，所以讀到的就是剛寫進去的那棵樹，暫存目錄在呼叫中被改名、換成符號連結或另一個目錄也一樣。
  - 驗證**前後**另外各檢查一次這個名字是否仍然指向釘住的那個目錄，不是就整個呼叫失敗：呼叫端收到那則固定的「暫存目錄不可用」訊息，伺服器的 stderr 寫著原因（`the private scratch directory was moved or replaced while the call was running`）：讀取本身已不靠名字，這一步是讓「目錄被動過」成為明確的錯誤，而不是悄悄成功。
  - 清除同樣走描述符：清空靠的是釘住的目錄本身（符號連結只刪連結、絕不跟隨），再依名稱移除它——名稱仍然指向它才移除。
  - 被改名搬走的，Linux 用 `/proc/self/fd`、macOS 用 `F_GETPATH` 找到它現在的位置，再相對於它現在所在目錄的描述符、確認那個名稱仍然就是它本身之後才移除（不經路徑：找到之後才被換成連結的上層目錄，或換到那個名稱上的另一個空目錄，都不會被刪）。
  - 找不到、或那個名稱已不是它，就留下一個已清空的空目錄並在 stderr 報告。

### 讀檔由 runtime 的載入器負責，伺服器沒有自己的一套

- 世界包裡的每個檔案，都是從 `--root`（或稽核目標）出發、逐段以 `O_NOFOLLOW` 往下開的（`open_beneath`）：任何一段是符號連結就失敗，開完用 `fstat()` 在**讀取任何位元組之前**確認是一般檔案；一個在列出之後才被換成 FIFO 的檔案會因為 `O_NONBLOCK` 而立刻開起來、立刻被型別檢查拒絕，不會讓單執行緒的伺服器卡在 `open()`。
  - 讀進來的位元組就是被驗證的位元組：沒有「檢查的是 A、驗證的是 B」，也沒有先複製一份再驗證。
  - `templates/` 與規格用同一個讀檔函式、固定在本倉庫的 checkout 上，不是 `--root`；跨世界轉換的規則是 SDK 的 `theseed.nexus`，不再從 checkout 讀檔載入。
- `--root` 與本倉庫的 checkout 都只在啟動時開啟一次（路徑裡的符號連結由核心解析這一次），描述符一直握著：之後每個要求的列目錄、檢查與讀檔都從這兩個描述符往下走（`theseed.fs.PackRoot`），不再用名字找。
  - 啟動之後有人把 `--root`、checkout 或它們的祖先目錄改名、換成符號連結或另一個目錄，伺服器看到的仍然是原本那棵樹；`--root` 整個被刪除時，工具一律回報找不到（`audit_pack` 的 `exit_status` 是 2），不會改讀那個名字現在指向的地方。
  - `--root` 是你的信任宣告，要防的是它**底下**的東西。
- 目錄用對描述符的 `os.scandir()` 惰性列舉（`scan_beneath`）：**每一個走訪到的項目，在被分類或過濾之前就先計入預算**，所以一個有幾百萬個項目的目錄只會讀到預算為止，不會先整個讀進記憶體；排序只作用在有界的結果上。稽核找區域的走訪是迭代的（不是遞迴，不會 `RecursionError`），最多 32 層，項目預算 20,000，超過就是 `exit_status` 2 的錯誤（沒有跑起來）。
- 這些預算（`ValidationLimits`）在 runtime 裡，命令列與 MCP 是同一套程式、傳入同一份預設值：項目 20,000（整個稽核的所有區域合計；找區域的走訪另有自己的 20,000）、讀取 64 MiB、深度 32 層。用完是一則有界的錯誤、進行中的區域在那裡停止、稽核標出未驗證的區域（見下），不是例外。
- 稽核走訪不跟隨任何連結，也**從不解析**它指向哪裡（連「它是不是目錄」都不去看：去看就得跟著連結走，可能走出 `--root`，Windows 上甚至可能連到網路位置）。
  - 所以每一個連結都以同一句話列在 discovery 區塊（`<路徑>: a link is not followed (what it points to is never looked at; a zone behind it would not be audited)`），不論它指向目錄、檔案還是不存在的地方，報告也就不會透露它指向哪裡；`--strict` 下這就是不通過。
  - FIFO 這類特殊檔案不是連結，在 runtime 不讀的位置上不會被打開，也不會被報告。
  - runtime 會讀的位置上（`README.md`、`environment.yaml`、`npcs/*.md` ……）若是連結或特殊檔案，就是該區域的錯誤。
- 這層需要 POSIX 的 descriptor 相對操作，或 Windows 的 `theseed.fs` windows 後端（每一層都相對於上一層的 handle 開啟）；兩者都沒有的平台，伺服器不啟動（見「啟動」）。

- **讀的是真實的目錄樹，沒有私有複本**：`validate_zone` 與 `audit_pack` 不先把世界包複製到私有目錄再驗證，而是直接讀 `--root` 底下的檔案（唯讀，逐層從釘住的描述符往下走）。
  - 所以一次呼叫進行中如果有人同時在改這些檔案，驗證結果可能混合了修改前後兩個狀態（例如一張 NPC 卡讀到舊版、同一區域的任務檔讀到新版）；但任何一次讀取都不可能跑到 `--root` 之外，每次呼叫的上限（目錄項目 20,000、讀取 64 MiB）也一樣有效。
  - 需要一致的結果時，請在沒有人寫入的時候呼叫；`validate_zone_files` 驗證的是你給的內容本身，不受這點影響。
- **路徑字面規則**：所有路徑都相對於 `--root`。絕對路徑、`..`、NUL、反斜線、`~`、磁碟機代號、超過 512 字元一律拒絕；`templates/` 與規格永遠讀本倉庫。
- **`--root` 就是你的信任宣告**：它底下的東西會被讀進驗證器。從網路下載的世界包，請自行判斷是否信任（與 `kernel/runtime/README.md` 的說明一致）。命令列與這個伺服器用的是同一個讀檔層與同一份 `ValidationLimits`（見上）。

### 驗證預算與診斷

- **YAML 有額外上限**（`ValidationLimits`：MCP 與 CLI 都帶）：
  - 每個檔案最多 50,000 個節點。
  - 嵌套最深 64 層。
  - **每個數字（整數或浮點數）最多 64 個字元**（更長的是該檔案的 `does not parse` 錯誤：六十進位整數 `1:1:1:…` 只是一個節點，轉換成本卻隨長度平方成長，節點上限擋不住它；在 3.10.7 之前連十進位整數也是）。
  - **anchor 與 alias 在兩條路徑上都一律拒絕**（範本不需要它們，卻最能放大記憶體）。
  - **明確標籤只收 `!!str`、`!!int`、`!!float`、`!!bool`、`!!null`、`!!seq`、`!!map`**，其餘（`!!timestamp`、`!!binary`、`!!set`、`!!omap`、`!!pairs`、自訂標籤）是該檔案的錯誤。
  - 字串裡出現非法的 Unicode 純量（未成對的代理對）在兩條路徑上都算該檔案的錯誤。
  - 值與標籤不符（`!!int ''`、`!!bool hi`）在 MCP 與 CLI 兩條路徑上都是該檔案的 `does not parse` 錯誤，不是例外。
- **整個驗證共用一份 YAML 工作預算**（一次 `audit_pack` 是一個驗證，所有區域加起來）：
  - 解析的文件數 20,000、YAML 位元組 32 MiB、節點 1,000,000——每個檔案各自的 50,000 個節點之外，這是所有檔案合計的上限（沒有它，幾千個各自合法的小檔案加起來仍是無界的工作）。
  - 用完是**一則有界的錯誤**，不是例外：進行中的區域在那裡停止（剩下的檔案不解析、跨檔案分析跳過），稽核則在那裡停下，其餘區域標為「未驗證」（報告裡的「audit stopped」區塊，算失敗）。
  - 同一個共用的 `world-pack.yaml` 在一次稽核裡**只解析一次**，之後每個區域拿到同一份資料與同一批錯誤（每個區域仍然各自列出它的問題，只是不再重算），所以一份有 1,000 個未知鍵的共用 manifest 不會被解析 500 次、也不會產生 500 × 1,000 則診斷。
- **診斷在產生的當下就有界，不是事後才截**（逐一列出的未知鍵數與每個檔案、每個區域的條數上限，MCP 與 CLI 都有）：
  - 一個映射最多逐一列出 10 個未知鍵，其餘併成一行並**照實計數**。
  - 一個檔案最多留 50 則錯誤。
  - 一個區域最多留 500 則，更多的只計數、不存字串。
  - 跨檔案分析另有自己的 200 則上限（見下）。
  - 訊息本身的渲染兩條路徑一樣有界：文字值只引前 60 字，清單與對照表只寫型別（`invalid value (a list)`），不展開；一則訊息只描述前 10 個鍵或名稱，從不對全部的鍵呼叫 `str()`（位數極多的整數——十六進位字面值沒有位數限制，轉成十進位字串會丟 `ValueError`——只有不帶 `ValidationLimits` 直接呼叫程式庫時才可能出現，渲染成 `(an integer of N bits)`；MCP 與 CLI 連這樣的數字本身都拒絕，見上）。
  - 「這個檔案有沒有錯」靠的是錯誤的**計數**，不是留下來的條數，所以錯誤多到存不下的檔案不會因此被當成合格。
- **旗標分析有明確預算**（MCP 與 CLI 都有）：
  - 每個區域最多 2,000 個世界旗標。
  - 20,000 條旗標規則邊（旗標規則加上 NPC `appears_when` 的條目）。
  - `npc_present` 展開成各 NPC 自己的 `appears_when` 要求之後最多 20,000 條依賴邊。
  - 前置條件與互斥分析最多 1,000,000 步。
  - 跨檔案分析最多列出 200 則問題。
  - 分析本身是迭代的（一條幾千個旗標的長鏈不是遞迴深度），互斥對只排序一次、傳遞閉包用位元集合。
  - 超過任何一項預算，就是該區域**一則有界的驗證錯誤**，分析在那裡停止；不會是例外、也不會是無界的記憶體。
  - NPC 卡片內文的程式碼圍籬以線性時間掃描（整份檔案都是空行也一樣）。
- **一次只做一件事，而且不能中斷**：伺服器是單執行緒的，呼叫期間不讀 stdin、也不處理 `ping`。
  - `audit_pack` 最多走訪 500 個區域（超過即列為 discovery 錯誤，`--strict` 下就是不通過），項目預算是 20,000 個（整個稽核的所有區域合計；素材也計）、讀取 64 MiB、32 層；`validate_zone` 是同樣的預算（只有它那一個區域）。
  - 要中斷長時間的驗證就送訊號：`SIGTERM`（或 `SIGHUP`）會轉成一個不會被 `except` 吃掉的例外，暫存目錄收乾淨後以結束碼 143（`SIGHUP` 是 129）離開（`SIGINT`，也就是 Ctrl+C，同樣處理，結束碼 130），不會再多回一個訊息（保證的範圍見上面「只有私有暫存目錄會被寫入」）。
  - 訊號本身也**另外被記下**：就算那個例外在途中被別的例外取代（曾經發生過：同一個描述符被關了兩次，`EBADF` 取代了訊號的例外，伺服器就把它當成一般錯誤答覆、繼續服務），主迴圈在每則訊息之間也會先看這個記錄，所以「要求停止」不會因為某個錯誤處理而遺失。

### 已知限制

- `validate_zone_files` 上限是 64 個檔案、單檔 256 KiB、總量 2 MiB（含 `world_pack`）。總量 2 MiB 比單行上限 1 MiB 大，所以正常請求打不到它；那是 handler 層的保險，測試直接呼叫 handler 驗證。
- 批次（僅 `2025-03-26`）每批最多**執行** 16 個請求（通知與回應不計入，第 17 個起各回一則 `-32600`），最多 1,024 個元素（超過就整批一則錯誤）；每則的結果各自受 256 KiB 限制，整批回答編碼後最多 `MAX_BATCH_RESPONSE_BYTES`（約 5 MiB），算到會超過時整批改回一則錯誤。
- `get_spec`／`get_template` 的文字、`audit_pack` 的報告仍可能被截斷（單份上限 128 KiB 起算，實際依整份回傳的序列化大小調整；`audit_pack` 被截斷時兩份文字的第一行都帶完整報告的失敗區塊數）。
- `validate_zone`／`validate_zone_files` 的 `errors` 最多 200 條（含最後一條「另有 N 個錯誤未列出（共 M 個）」），全部合計另有 32 KiB 上限；runtime 端另外把一個映射的未知鍵、一個檔案、一個區域的錯誤分別限在 10／50／500 條（見上）。
- 回傳的 `zone_id`／`quest_id` 最長 512 字元（更長的值會被截斷，避免單一欄位吃掉整個回傳預算）。
- YAML 的總工作量有彙總上限（見上，一個驗證 1,000,000 個節點）；一個真的很大的世界包（例如幾百個各有幾百個檔案的區域）可能因此在某個區域被停下，要驗證它得分成幾次 `audit_pack`（`path` 指到子目錄）。
- `nexus_convert` 的欄位限制與 `nexus/character-conversion.schema.json` 一致：
  - `avatar_id` 符合 `^[a-z0-9_-]{3,40}$`。
  - `display_name` 最多 48 字元。
  - `height_m` 在 0.8–2.6。
  - `combat_level_normalized` 在 1–200。
  - `skills`／`suspended_skills` 為 0–1000 的整數（各自最多 256 項）。
  - `titles` 最多 64 項且每項最多 200 字元。
  - 回傳前會再對一次 packet 的必填欄位與 `integrity_hash` 格式，不合格就當工具錯誤。
  - `target_profile` 只接受 `theseed.nexus`（`scripts/nexus_convert.py`）目前的三個世界設定檔（schema 的 enum 就是那份清單）。
- 驗證結果只反映 runtime 目前支援的格式；`boss.md`、`item.md`、`skill.yaml`、`audio.md`、`guild.md` 這些範本還沒有 runtime 層級的驗證，`scaffold_zone` 也不會產生它們。
