# 🧠 `kernel/runtime/` — 敘事層參考實作

[`KERNEL_SPEC.md`](../KERNEL_SPEC.md) §4 定義了結構化世界旗標與 NPC 知識邊界；§3 讓每個世界在 `world-pack.yaml` 選擇自己的規則，包括 `ruleset.magic_system`。本目錄是 §4 **可以執行**的最小參考實作，並遵守世界在 §3 宣告的魔法規則。

## 兩個原則

**一、先驗證，再執行。** 區域裡的每個檔案都必須完全符合下面「資料格式」所列的 Seed 範本寫法——欄位名稱與值的型別都要對（`templates/` 裡附的範本本身可以直接組成一個合格的區域，測試會確認這一點）。只要有任何一處不符，就列出所有錯誤，整個區域拒絕執行——不做部分接受，也不猜測非標準寫法的意思。`--audit` 就是這個驗證器。

**二、引擎握有狀態，模型只負責敘事。**

| 角色 | 負責 |
| :--- | :--- |
| **引擎（程式）** | 依區域檔案**確定性**計算時間與週期、氣溫、天氣（可重現的 seed）、世界旗標、NPC 作息與登場條件 |
| **規劃者（LLM，低溫）** | 先決定這一回合要發生什麼、誰登場，以及玩家的行動是否滿足某個旗標的條件（JSON）。規劃先經守門驗證；若提出的旗標被拒絕或安排了不得登場的人物，本回合直接作廢，敘事者不會被呼叫 |
| **敘事者（LLM）** | 照驗證後的規劃寫出 `narration`／`present`（場景中實際在場的人物）／`dialogue`／`choices`，格式由 JSON schema 鎖定；`present` 與發言者只能從驗證後的登場名單中選 |
| **守門（程式）** | 提交前驗證：回應格式；發言者必須是目前可登場的 NPC（有規劃時再比對規劃中的登場名單；別名正規化為正式名稱）；旗標必須已宣告、符合 `flag_rules`（`npc_present` 以敘事者最終寫出的 `present` 檢查）、不與已成立旗標互斥、每回合最多一個；世界宣告 `magic_system: none` 時檢查魔法描寫 |

兩份 schema 的欄位永遠固定（沒有適用內容時是空清單），提示詞照同一套欄位說明。模型的回應除了交給服務端的 grammar，也會在本地依同一份 schema 檢查（必填欄位、未知欄位、名單、數量），並要求發言者都列在 `present` 裡；別名與 id 會先正規化成正式名稱再檢查。`speaker` 與旗標提案都是 **enum**：還不能登場的 NPC、目前不能成立的旗標，根本不在可選清單裡。登場名單的上限會隨任務需要的人數調整。**旗標相關的拒絕一律不重試**：規劃者或敘事者提出不能成立的旗標、一次提出超過一個、格式錯誤的 `set_flags`、敘事者寫的 `present` 讓旗標條件不成立、計畫模式下敘事者自己提案旗標、模型輸出含重複的 JSON 鍵——這些情況整回合直接作廢。被拒絕的結果在同一回合內沒有第二次機會，因此不需要判斷「重試是不是換湯不換藥」。重試只保留給與旗標無關的問題（格式錯誤、魔法描寫、重複敘述、模型服務錯誤如 429／逾時／連線失敗），規劃與敘事各有一份共用的嘗試次數（預設 2 次）。作廢的回合不成立旗標、不寫入歷史、不推進時間，並附上引擎的原因註記。

## 用法

需要 Python 3.10+ 與 PyYAML。模型端可以是任何提供 `/chat/completions` API、並支援 `response_format: json_schema` 的服務（本機或雲端皆可）。

```bash
# 驗證：ROOT 底下每個含 environment.yaml 的區域（不需模型）
# --strict：有任何區域不合格、或找不到區域時以非零結束，可放進 CI
python kernel/runtime/seed_runtime.py --audit kernel/runtime/examples/mistweir --strict

# 看第一回合實際送出的規劃者與敘事者請求、以及兩份 schema（不需模型；敘事者請求裡附的是標明為佔位的規劃）
python kernel/runtime/seed_runtime.py --zone kernel/runtime/examples/mistweir/zones/zone-001 --dry-run

# 遊玩（金鑰只從 SEED_LLM_API_KEY 讀取；不需要金鑰的本機服務可以不設）
export SEED_LLM_API_KEY=...
python kernel/runtime/seed_runtime.py --zone kernel/runtime/examples/mistweir/zones/zone-001 \
  --base-url http://127.0.0.1:8080/v1 --model your-model

# 測試
python kernel/runtime/test_seed_runtime.py
```

遊戲內指令：`/look`（不耗時）、`/wait 30`、`/time`、`/flags`、`/npcs`、`/quests`、`/quit`。`--script 檔案` 可以逐行讀入行動。`--no-plan` 會略過規劃者，改由敘事者提案旗標；被拒絕的提案（含漏寫必填的 `set_flags`）同樣直接作廢本回合。模型若會輸出思考過程，可以用 `--extra-body` 傳入該服務關閉思考的參數。

### 網路與信任邊界

- 請求只送往 `--base-url`（限 `http`／`https`），**不跟隨任何轉址、也不使用環境變數設定的代理**，避免金鑰與提示被帶到其他主機。
- 金鑰只從 `SEED_LLM_API_KEY` 讀取，不會自動撿用其他服務的環境變數，也不提供命令列參數（避免留在 shell 歷史與行程列表）。
- **信任邊界由使用者指定**：`--pack-root`（預設為目前的工作目錄）。區域必須在邊界之內，邊界到區域之間不能有符號連結目錄；`world-pack.yaml` 只在這段路徑內尋找。`--audit ROOT` 以 ROOT 為邊界。區域內的檔案必須是一般檔案，符號連結一律拒收。從網路下載的世界包，內容仍會進入模型的提示，請自行判斷是否信任。

## 資料格式

所有 YAML 都拒絕重複的鍵；檔案以 UTF-8 讀取（可含 BOM），無法解碼會回報為該檔案的錯誤。日期樣式的值一律當作字串。下面列出的每個欄位都會檢查型別；未列出的鍵一律視為錯誤。命令列的驗證沒有其他上限；`scripts/seed_mcp.py` 會額外傳入 `ValidationLimits`，把一份刻意放大的輸入變成該檔案（或該區域）的一則有界錯誤，而不是無界的工作：每個檔案 50,000 個節點、嵌套 64 層、每個數字最多 64 個字元（更長的是該檔案的 `does not parse` 錯誤：六十進位整數 `1:1:1:…` 只是一個節點，轉換成本卻隨長度平方成長），**整個驗證（一次稽核的所有區域合計）20,000 份文件、32 MiB、1,000,000 個節點的共用預算**（用完是一則有界的錯誤，稽核在那裡停下並標出未驗證的區域；`YamlBudgetSpent` 不是某個檔案的 YAML 錯誤）；診斷在產生的當下就有界：一個映射最多逐一列出 10 個未知鍵（其餘照實計數、併成一行），一個檔案最多留 50 則錯誤、一個區域最多留 500 則（`Diagnostics` 保留前面的、其餘只計數，判斷「這個檔案有沒有錯」用的是計數不是留下的條數），稽核報告在 256 KiB 的位元組上限下逐步累積、失敗區塊與錯誤總數另有完整的計數器（`run_audit_report`）；同一個 `world-pack.yaml` 在一次稽核裡只解析一次，各區域拿到同一份資料與同一批錯誤；拒絕 anchor／alias；明確標籤只收 `!!str`、`!!int`、`!!float`、`!!bool`、`!!null`、`!!seq`、`!!map`（`!!timestamp`、`!!binary`、`!!set` 與自訂標籤都拒絕）；拒絕未成對代理對的 Unicode 純量；每區 2,000 個旗標、20,000 條邊（旗標規則加上 NPC `appears_when` 的條目）、`npc_present` 展開成各 NPC 自己的 `appears_when` 之後最多 20,000 條依賴邊、前置與互斥分析最多 1,000,000 步，以及跨檔案分析最多列出 200 則問題（超過就在那裡停下並多一則說明）。這些上限只由呼叫端傳入，CLI 不套用。有三件事對兩條路徑一樣：值與標籤不符（`!!int ''`、`!!bool hi`）是該檔案的 `does not parse` 錯誤，不是例外；旗標前置條件的分析是迭代的（一條幾千個旗標的長鏈不再受遞迴深度限制），NPC 卡片內文的圍籬掃描是線性時間（整份檔案都是空行也一樣）；訊息裡的值與名稱一律有界——值的 `repr` 在 200 字元以內逐字照舊（`invalid value [1, 2, {'a': 'b'}]`），更長的截短，一則訊息最多列 10 個鍵或名稱、其餘寫成「… and N more」，從不對全部的鍵呼叫 `str()`（位數極多的整數鍵會讓 `str()` 丟 `ValueError`）。除此之外輸出與之前相同。

```text
<pack root>/world-pack.yaml          ruleset.magic_system 必須是 none / elemental / tactical_tech / custom
<zone>/README.md                     選填；frontmatter 照 templates/zone-README.md；「空間／地標」段的 **粗體地點** 會被當成地點原文檢索
<zone>/environment.yaml              templates/environment.yaml（sensory bus）
<zone>/npcs/*.md                     templates/npc-persona.md
<zone>/quests/*.md                   templates/quest.md
```

**environment.yaml**：只接受 sensory bus 的鍵（`schema`、`zone_id`、`zone_name`、`diameter_km`、`gravity_g`、`atmosphere`、`sight`、`hearing`、`touch`、`smell`、`taste_local_specialties`）加上選填的 `cycles`。必要：`atmosphere.temperature_c`（數字）、`hearing.layers`、`touch.ground_materials`、`smell.primary_notes`（非空的文字清單）。`atmosphere.weather_cycle` 選填（有寫就必須是非空的名稱清單）。沒有 `cycles` 時使用預設的一日四時段：`morning`／`afternoon`／`evening`／`night`（與 NPC 範本的作息鍵一致）。

```yaml
cycles:                       # 選填；第一個是主週期
  - id: "lantern_day"
    phases:                   # 每個時段：id（整個區域唯一）、duration_min（正整數）、temp_c_range [開始, 結束]（時段內線性變化，可遞減）；name / note 選填
      - {id: "morning_mist", name: "晨霧", duration_min: 20, temp_c_range: [12, 15]}
```

**npcs/*.md**：不寫 frontmatter，**恰好一個** ```` ```yaml ```` 區塊、沒有其他程式碼區塊。鍵只能是 `npc_id`、`name`、`role`、`is_ai_npc`、`height_m`、`aliases`、`appears_when`、`persona`；`persona` 只能是 `speech_style`、`knowledge_scope`、`values`、`daily_routine`、`boundaries`。必要：`speech_style`、`knowledge_scope.knows`、`knowledge_scope.does_not_know`（皆非空）、`daily_routine`（鍵必須是本區的時段 id）。

```yaml
aliases: ["燈守", "Edwin"]          # 選填：其他稱呼
appears_when:                       # 選填：登場條件（只接受 requires_flags）
  requires_flags: ["mw_shallows_relit"]
```

`npc_id`、`name`、`aliases` 共用同一個命名空間，整個區域內不得重複。

**quests/*.md**：必須有 frontmatter，鍵只能是 `quest_id`、`title`、`type`、`zone_id`、`recommended_level`、`repeatable`、`prerequisites`、`flag_rules`。旗標的宣告方式：內文的 `world_flag.<name> = true`（只認正向賦值），或 `flag_rules` 的鍵。每個任務至少宣告一個旗標。

```yaml
flag_rules:                 # 選填：旗標的成立條件
  mw_beast_slain:
    requires_flags: ["mw_shallows_relit"]
    excludes_flags: ["mw_beast_driven_off"]   # 兩兩互斥；只對列出的這一對生效
    phases: ["lantern_night"]                  # 本區的時段 id；空 = 任何時段
    npc_present: []                            # 本區的 npc_id；必須真的出現在本回合
    trigger: "給規劃者看的自然語言條件"
```

README 或任務宣告了 `zone_id` 時，`environment.yaml` 也必須宣告，而且三者一致。`flag_rules` 引用的旗標、時段、NPC 都必須存在，而且不能形成循環（含「旗標需要某 NPC 在場、而那位 NPC 的 `appears_when` 又需要這個旗標」），前置條件（含經由 NPC 登場條件帶進來的）也不能同時包含一對互斥的旗標；每條規則必須是 mapping（無條件就寫 `{}`）；同一個旗標的規則只能在一個任務裡定義（其他任務可以在內文用 `world_flag.<name> = true` 一起宣告）。

這幾個選填欄位（`cycles`、`aliases`、`appears_when`、`flag_rules`）目前不在 `templates/` 裡，與外部世界包 World #001 的 RFC-0002 討論中的提案一致；要不要寫進範本，應該另外走 RFC。

範例世界 [`examples/mistweir/`](./examples/mistweir/) 是完全原創的單區世界，三種選填欄位都有示範：擺渡人小芮要等 `mw_shallows_relit` 成立後才會登場；水獸「驅離／擊殺」兩個結局只在燈夜時段、且互斥。

## 已知限制

- 「玩家的行動算不算達成 `trigger`」仍由規劃者判斷。守門能擋掉時段、前置、互斥、登場人物不符的提案，但擋不住語意上的誤判。
- 魔法檢查是關鍵字＋同一子句內緊接在前的否定或「試圖」判斷，換句話說的超自然描寫抓不到。
- 戰鬥（`kernel/combat-physics.schema.yaml` 的幀數據）、生態與經濟平衡（§2）尚未接入。
- 檔案的檢查與讀取是兩個步驟；若世界包在執行期間被並行修改，理論上存在競態。請不要對執行中的世界包目錄給予不受信任的寫入權限。
- 有些 grammar 後端不會強制 `maxItems` 等限制，所以回應另外在本地依同一份 schema 檢查；超過選項上限、名單外的人物都會要求重寫。
