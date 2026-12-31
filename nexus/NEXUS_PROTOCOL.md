# The Seed Nexus：跨世界角色交換協定 v2

用 The Seed 做出來的世界，不是各自封閉的。兩個世界包都宣告了 `nexus_compatibility`，玩家就能帶著自己的角色從一個世界走到另一個世界：身分、外觀、稱號與練出來的熟練度跟著走，貨幣與世界專屬物品留在原地，回到原世界時原樣取回。

這份文件是 v2。v2 的封包是 `the-seed/nexus-avatar/v2`（[`nexus-avatar-v2.schema.json`](./nexus-avatar-v2.schema.json)），由來源部署簽章。v1 封包（[`character-conversion.schema.json`](./character-conversion.schema.json)）仍可讀取，見「v1 相容」。

程式在 SDK 的 `theseed.nexus`（`sdk/python/theseed-nexus`），指令是 `seed nexus`。

---

## 五條法則

1. **身分與外觀延續。** `avatar_id`、`display_name`、稱號、外觀（身高、體型比例、外觀參照）原樣帶走。目標世界的外觀範圍較窄時，數值夾進範圍內，原值另外保存，下一個世界看到的仍是原值。
2. **熟練度換算，不灌水。** 熟練度（0–1000）以「標準技能域」交換。目標世界依自己的轉換設定換成本地技能，倍率在 0 到 1 之間，不會超過上限。
3. **貨幣與世界專屬物品不轉移。** 它們留在來源世界；封包只帶一個保管參照 `origin_vault_ref`，說明東西放在哪裡。轉換設定也不能改這條（`transfer` 欄位只接受 `stays_in_origin`）。
4. **規則相容：暫停，不刪除。** 目標世界不允許的技能域（例如 World #001 這類無魔法世界的 magic）會暫停。暫停的熟練度完整保存，到了允許的世界就恢復。
5. **來回不失真，進步帶得回來。** 角色離開「原世界」（home）時，原世界把自己的原生技能做成快照並簽章，也記進自己的紀錄；角色從此「外出中」，原世界不再匯出它，直到它回來或營運者明確放棄。其他世界只負責帶著走，不套用。回到原世界、簽章驗證通過，而且這份快照是原世界記錄的最新一份、還沒還原過時，用快照還原；在外面練出來的進步依原世界的轉換設定換算回來，每個技能取較高的一邊。在外面新學、原世界角色沒有的技能，只有兩個世界互相宣告為夥伴時才帶回。

---

## 轉換設定（conversion profile）

世界包在 `world-pack.yaml` 宣告：

```yaml
nexus_compatibility:
  accepts_inbound_avatars: true
  exports_outbound_avatars: true
  conversion_profile: "standard_melee_v1"
  partners: [winged-realm]       # 選填：宣告為夥伴的世界，見「新技能（夥伴世界）」
```

`conversion_profile` 指向 [`seed/profiles/<id>.yaml`](../seed/profiles/)。規則寫在資料裡，不寫在程式裡。

- id 只能是 `[a-z0-9_]{1,64}`。先檢查 id，再組路徑，所以 id 不能跳出 profiles 目錄；目錄內的符號連結也不跟隨。
- YAML 用安全載入（SafeLoader）：不建物件、不接受錨點與別名、不接受重複鍵。
- 標準技能域清單在 [`seed/profiles/domains.yaml`](../seed/profiles/domains.yaml)。每個技能域屬於一個分類（melee、magic、crafting……），分類用來整類暫停。
- `seed audit --strict`：世界包的 `conversion_profile` 找不到、id 不合格或檔案格式不對，稽核失敗（`## ✗ nexus conversion profile`）。世界包開啟交換（`accepts_inbound_avatars` 或 `exports_outbound_avatars` 不是 `false`；沒寫視為開啟）卻沒寫 `conversion_profile`，或 `world_id` 不符合 `[a-z0-9][a-z0-9_.-]{0,63}`，也一樣失敗：嚴格稽核通過的世界包，`export` 與 `import` 一定讀得了。兩個開關都是 `false` 時不需要轉換設定。`partners` 寫了就必須是最多 64 個世界 id 的清單、不重複、不含自己，否則嚴格稽核也失敗（`read_world` 同樣拒絕）。
- 格式不對一律是 `ProfileError`，不會默默當成別的值，也不會變成 `TypeError` 中止稽核。例如 `suspend.domains: false`、`map: null` 不會被當成空的；`domains.yaml` 的 `category: [melee]` 會被拒絕。欄位沒寫才用預設值。
- 一個 `map` 項目不能把別的技能域換成某個技能域靠 `default_ratio` 同名保留的名字（例如在 `default_ratio: 0.85` 下把 `one_handed_sword` 對應到 `cooking`）：兩個技能域會變成同一個本地技能，再匯出時熟練度會算到錯的技能域上。那個技能域自己也列進 `map`、被暫停，或 `default_ratio: null` 時才可以。
- 被暫停的技能域（`suspend` 列出的技能域與分類）不靠 `default_ratio` 同名保留：在這個世界沒有本地技能，同名的本地技能也不代表任何技能域。所以匯出時，這樣的本地技能不會當成活躍的技能域送出、蓋掉角色原本的暫停值（`suspended_skills`）。

格式（`nexus_profile: 1`）：

```yaml
nexus_profile: 1
profile_id: standard_melee_v1      # 與檔名相同
display_name: 標準近戰（無魔法）
status: provisional                # stable | provisional | demo
legacy_v1: false                   # true：v1 轉換器某個目標世界的 v2 設定檔
skills:
  cap: 1000                        # 換算後的上限
  default_ratio: 0.85              # map 沒列的技能域：同名保留、乘這個倍率；null 表示暫停
  map:
    one_handed_sword: {local: one_handed_sword, ratio: 0.85}   # 倍率 (0, 1]
    tracking_scouting: {local: tracking_scouting, ratio: 0.85, returns: false}  # 外面的進步不帶回（預設 true）
  suspend:
    categories: [magic]
    domains: [firearms]
appearance:
  height_cm: {min: 140, max: 210}
  proportions: {min: 0.8, max: 1.25}
transfer:
  currency: stays_in_origin
  world_exclusive_items: stays_in_origin
```

另外允許三個選填欄位：`revision`（正整數，設定檔的修訂號）、`currency`（mapping）、`notes`（文字）；轉換都不讀。其他欄位一律拒絕。

目前的設定檔：

| id | 用途 |
| :--- | :--- |
| `standard_melee_v1` | 標準近戰、無魔法；範例世界「霧堰」用 |
| `social_crafting_v1` | 社交與製作（暫定，見 `social_crafting_v1.md`） |
| `floating_tower_melee`、`winged_fantasy_realm`、`ballistic_frontier` | 示範世界（`status: demo`）；v1 轉換器三個目標世界的 v2 設定檔（`legacy_v1: true`） |

SDK 套件內附一份 `seed/profiles/*.yaml` 的複本（`theseed/nexus/profiles/`），安裝後在 checkout 外也能用；測試確保兩份相同。

---

## 封包 `the-seed/nexus-avatar/v2`

每一層都 `additionalProperties: false`。

| 欄位 | 內容 |
| :--- | :--- |
| `schema` | `the-seed/nexus-avatar/v2` |
| `packet_id` | UUID4 |
| `exported_at`、`expires_at` | UTC 時間（`YYYY-MM-DDTHH:MM:SSZ`，只接受 ASCII 數字，介於 `2000-01-01T00:00:00Z` 與 `9000-12-31T23:59:59Z`）；兩個都必填，`expires_at` 最多在 `exported_at` 之後 30 天 |
| `nonce` | 16–64 個隨機位元組（base64url） |
| `origin` | `world_id`、`deployment_id`、`key_id`：哪個世界的哪個部署、用哪把金鑰匯出；`partners`（選填）：匯出世界宣告為夥伴的世界 id（取自它自己世界包的 `nexus_compatibility.partners`，排序、不重複、不含自己，1–64 個），在簽章範圍內 |
| `target` | `world_id`（必填）、`deployment_id`（選填）：這個封包只給哪個世界（哪個部署）匯入 |
| `avatar_id`、`display_name`、`titles` | 身分與稱號 |
| `appearance` | `height_cm`（50–300）、`proportions`（具名比例，0.5–2.0，1.0 是該身高的標準體型）、`appearance_ref`（不透明字串，最多 256 字元） |
| `skills` | 標準技能域 → 熟練度（0–1000） |
| `suspended_skills` | 暫停中的技能域，完整保存；與 `skills` 不重疊 |
| `origin_vault_ref` | 來源世界保管貨幣與專屬物品的參照 |
| `home` | 原世界封存的快照（見「來回規則」） |
| `integrity` | SHA-256 摘要 |
| `signature` | ed25519 簽章 |

外觀欄位對應人形角色系統：身高、體型比例、外觀參照。`appearance_ref` 指向完整外觀資料，Nexus 不解讀。比例名稱建議用 `head`、`shoulder_width`、`chest`、`waist`、`hip`、`arm_length`、`leg_length`、`torso_length`。

文字欄位（`display_name`、`titles`、`appearance_ref`、兩個 `origin_vault_ref`）不能有看不見或會偽裝的字元：控制字元（C0、DEL、C1）、行與段落分隔符（U+2028、U+2029）、格式字元（bidi 覆寫與隔離、零寬空白、BOM、軟連字號等 Unicode Cf 類）、私用區（Co）、未指派碼位與非字元（Cn，例如 U+FFFF；以執行中 Python 的 Unicode 版本為準），以及其他顯示為空白的字元（例如 U+3164）。例外是 ZWNJ、ZWJ 兩個連接符：emoji 組合與好幾種文字需要它們，整個 SDK 都這樣處理（`theseed.core.text.ALLOWED_FORMAT`）。另外：只由空白組成、或頭尾有空白（含全形空白與 NBSP；「Alice」與「Alice␠」看起來一樣）的文字拒絕；同一個字元後面連續超過 8 個組合符號也拒絕。文字中間的 NBSP 可以。

`home.sealed_at` 不能晚於封包的 `exported_at`（容許 5 分鐘誤差）：快照一定先封存，才會有帶著它的封包。

### 正規化 JSON

摘要與簽章都算在正規化 JSON 上：鍵排序、無空白（`,` `:`）、UTF-8 不跳脫、整數值的小數寫成整數（`174.0` → `174`）。以下一律拒絕：NaN、Infinity、超過 ±(2^53−1) 的整數、絕對值在 1e-4 到 1e15 之外的非整數（在這個範圍內 Python 的 `repr` 一定寫成一般小數；1e-4 以下會寫成 `1e-05` 這種指數形式，別的語言很難寫出一樣的位元組）、不成對的代理字元、超過 32 層的巢狀。讀檔時也拒絕重複鍵；封包檔最大 256 KiB。

簽章與公鑰的 base64 只接受唯一的正規寫法：簽章 64 位元組，`==` 前最後一個字元只能是 `A`、`Q`、`g`、`w`（多出的 4 個位元必須是 0）；公鑰 32 位元組，`=` 前最後一個字元的 2 個多餘位元必須是 0。

### 簽章的用途前綴

封包簽章與 home 封存用同一把部署金鑰，所以簽的位元組前面各加一段固定前綴，讓一份簽章不可能被當成另一種用途驗過（domain separation）：

| 用途 | 簽的位元組 |
| :--- | :--- |
| 封包 `signature` | `the-seed/nexus-avatar/v2 packet` + NUL（0x00）+ 去掉 `signature` 的正規化封包 |
| home `seal` | `the-seed/nexus-avatar/v2 home-seal` + NUL + 去掉 `seal` 的正規化 home 區塊 |

`integrity` 摘要不加前綴（它不是簽章）。

### 摘要不是來源證明

`integrity` 是「去掉 `integrity` 與 `signature` 後」的 SHA-256。它只能發現傳輸損壞。任何人改了內容都能重算，所以它**不能**證明封包來自誰。證明來源的是簽章。

---

## 信任模型

- 每個部署（某個世界的一份實際運作）有自己的 ed25519 金鑰：`seed nexus keygen`。
- 匯出時，部署金鑰對「封包用途前綴＋去掉 `signature` 的正規化封包」簽章。
- 目標世界維護信任清單，列出接受的公鑰，以及每把金鑰可以代表哪些世界：

```yaml
nexus_trust: 1
keys:
  - deployment_id: mw-main
    key_id: k20261219
    public_key: "<32 位元組，base64>"
    world_ids: [mistweir-example]
```

`keys` 一定要寫，而且是清單；沒寫、`null`、`false`、`{}`、`""`、`0` 都是格式錯誤（`NexusTrustError`），不會當成空清單。`keys: []` 是合法的清單，表示不信任任何金鑰。

匯入時依序檢查，任一不過就拒絕，並說明原因：

| 情況 | 原因代碼 |
| :--- | :--- |
| 不符合 v2 格式 | `invalid` |
| 摘要不符（內容損壞或被改） | `damaged` |
| 沒有簽章（非開發模式） | `unsigned` |
| 沒給信任清單 | `no_trust_list` |
| 金鑰不在信任清單 | `untrusted_key` |
| 金鑰在清單，但不能代表 `origin.world_id` | `world_not_allowed` |
| 簽章不符（含非正規寫法的簽章值） | `bad_signature` |
| `target.world_id` 不是本世界；或封包指定了 `target.deployment_id`，但不是本部署 | `wrong_target` |
| 已過期 | `expired` |
| 匯出時間或 home 封存時間在未來（容許 5 分鐘誤差） | `future` |
| 同一個來源（`origin.world_id` 與 `origin.deployment_id`）的 `packet_id` 或 `nonce` 已在匯入紀錄中 | `replay` |
| 目標世界不接受匯入 | `closed` |
| 角色的原世界就是本部署，但快照不能還原（較舊的、已還原、已放棄、封包未簽章、封存簽章不符……）：匯入會蓋掉本世界保留的角色，所以拒絕；營運者可用 `--as-visitor` 改當訪客匯入 | `home_not_restorable` |
| 訪客換算後下一次匯出不了（例如暫停技能域超過封包能帶的 256 個）：匯入了就再也離不開，所以拒絕，不交付也不記錄。回到原世界、快照還原成立時不因此拒絕（見「進入時」） | `unexportable` |

匯出也有三個拒絕代碼：角色在原世界「外出中」時，原世界不再匯出它（`away`）；用紀錄目錄匯出過的訪客，再以訪客身分匯入**這個部署**之前，這個部署不再匯出它（`departed`）；角色的技能代表的技能域、或暫停技能域超過封包上限 256 個，封包做不出來時（`unexportable`，不記錄任何東西）。見「外出中」與「進入時」。

- 匯入紀錄（ledger）是每個部署私有目錄裡的 `nexus-imports.jsonl`，在排他鎖下讀取、建索引、追加。同一個目錄也記錄這個部署封存的 home 快照與送走的訪客（見「來回規則」），所以匯出與匯入要給同一個目錄。被拒絕的封包不留紀錄。
- 防重放以來源區分（`Ledger.seen_from`）：`packet_id` 與 `nonce` 只跟**同一個來源**（`origin.world_id`、`origin.deployment_id`）匯入過的封包比對。重放的封包一定來自簽它的那個來源；另一個受信任的來源就算事先看到別人封包的 `packet_id` 或 `nonce`，先送一個同 id 的封包，也擋不掉真正的那一個。
- 查詢類操作（`status`、函式 `is_away`、`away_status`、`pending_export`）與 `release`（`release_avatar`）都不建立紀錄目錄或紀錄檔：目錄不存在，或目錄在、裡面卻沒有紀錄檔（`nexus-imports.jsonl`，從沒記錄過任何事），都是錯誤（結束碼 2），不會被當成「空的紀錄、不在外出中」，目錄裡也不留下鎖檔。路徑打錯時因此不會誤判。紀錄檔在時，查詢和其他操作一樣先取得鎖再讀；鎖檔（`nexus-imports.lock`）不存在就會建立它。`status`（以及 `is_away`、`away_status`、`pending_export`）不改動紀錄檔與封存檔；`release` 成功時（`release_avatar`）會追加一筆撤銷紀錄（`home_released` 或 `visitor_released`），也和其他寫入一樣，可能把不再需要的紀錄移到封存檔、重寫紀錄檔。`release` 被拒絕時，以及紀錄被拒絕時，兩個檔案都維持原樣。
- 紀錄只留還會影響判斷的條目，其餘在同一把鎖下以原子替換重寫：
  - 封包過期超過 1 天的匯入紀錄直接清掉（那個封包在查紀錄之前就會以 `expired` 拒絕）。
  - 每個角色**最新的一筆** home 紀錄（封存、還原或放棄）一律保留：之後要不要還原、角色是不是本部署的、是否外出中，都只看這一筆。被同一角色較新 home 紀錄取代的封存與放棄紀錄，以及封包已過期超過 1 天的還原紀錄（在那之前它的 `packet_id`、`nonce` 仍擋重放），移到同目錄的 `nexus-archive.jsonl`（0600，Nexus 不再讀取；是「誰用掉或放棄了哪份快照」的證據，給營運者查）。
  - 訪客的離開紀錄（`visitor_departed`）同理，但以「角色 × 寫它的部署」為單位：每個部署對每個角色最新的一筆到場或離開紀錄各自保留，是離開紀錄就留著，被同一部署較新紀錄取代的移到封存檔。
  - 所以紀錄的大小跟「出過門的角色數」成正比，不跟往返次數成正比；快照仍然只能用一次。先寫封存檔、再重寫紀錄：中途當機時一筆紀錄最多同時出現在兩邊，不會兩邊都沒有。v1 封包（開發模式）沒有效期，它的紀錄不清。
- **紀錄格式完全嚴格，從 v2 首次發佈起算。** 每一行都必須是這一版會寫的七種紀錄之一，而且欄位完全一致：該有的欄位都在、型別正確，沒有其他欄位（`RECORD_FIELDS`）。「文字」是 JSON 字串；「時間」是 `YYYY-MM-DDTHH:MM:SSZ` 的 UTC 時間，範圍同封包時間。種類由 `event` 決定；沒有 `event` 的是匯入紀錄，帶 `legacy_integrity` 的是 v1 匯入，帶 `home_snapshot_id` 的是還原，其餘是 v2 匯入（`record_kind`）。

  | 種類 | 欄位（未註明者為文字） |
  | :--- | :--- |
  | `home_sealed` | `event`、`recorded_at`（時間）、`avatar_id`、`deployment_id`、`snapshot_id`、`sealed_at`（時間）、`key_id`、`exported_packet_id`、`target_world`、`expires_at`（時間） |
  | `home_released` | 同 `home_sealed`，但以 `released_at`（時間）取代 `recorded_at` |
  | `visitor_departed` | `event`、`departed_at`（時間）、`avatar_id`、`deployment_id`、`exported_packet_id`、`target_world`、`expires_at`（時間）、`home_world`、`home_deployment` |
  | `visitor_released` | `event`、`released_at`（時間）、`avatar_id`、`deployment_id`、`departed_at`（時間）、`exported_packet_id`、`target_world`、`expires_at`（時間） |
  | v2 匯入 | `imported_at`（時間）、`avatar_id`、`deployment_id`、`origin_world`、`trust`（`signed` 或 `unsigned (development mode)`）、`packet_id`、`nonce`、`origin_deployment`、`expires_at`（時間） |
  | 還原（v2 匯入，快照還原成立） | v2 匯入的欄位，`trust` 只能是 `signed`，另加 `home_snapshot_id`、`origin_key_id`、`home_sealed_at`（時間）、`home_deployment_id` |
  | v1 匯入（開發模式） | `imported_at`（時間）、`avatar_id`、`deployment_id`、`origin_world`、`trust`（`legacy v1 (development mode)`）、`legacy_integrity` |

  - 有任何一行不符合，就拒絕整份紀錄（`check_record`，`NexusError`，結束碼 2，一行訊息）：不部分讀取、不略過、不保留未讀、不猜。訊息指出第幾行（`FileLedger`；`MemoryLedger` 與 `split_entries` 是第幾筆），以及錯在哪裡：哪個欄位缺了、型別不對，或多了哪些欄位，只列欄位名稱，不帶欄位的值。這份紀錄不交付、不回答查詢、不寫入任何東西。
  - 缺欄位或型別不對：v2 發佈前的開發中間版本寫過這種紀錄，例如離開、到場紀錄沒有 `deployment_id`。訊息說明兩種處置：紀錄是開發版本寫的，就刪除（連同封存檔）後重建；如果這是本部署正式使用的紀錄，被手改或損壞，**不要刪**，把那一行改回原樣。刪掉正式紀錄的後果是：已匯入、還沒過期的封包可能再被匯入一次，外出中的角色也不再算外出中。
  - `event` 不認得（較新版本寫的種類，或不是文字）：訊息說明這份紀錄可能由較新版本寫出，請用相同或更新的版本開啟。這條取代舊規則「保留較新版本寫的不認得事件」：這一版不保留、也不清除它讀不懂的紀錄。
  - 多了這一版不寫的欄位：可能是較新版本寫的，也可能是開發中間版本；訊息兩種處置都列出。
  - 不是 JSON 物件的一行：紀錄在那一行損壞，請人改回原樣。
  - 這一版要寫入的每一筆紀錄，寫入前也做同樣的檢查；過不了就不寫，所以這一版不會寫出自己讀不回的紀錄。
  - 每一行先依封包的嚴格規則讀取（`canonical.parse_json`）：重複的鍵、不是 UTF-8 的位元組、超過 32 層的巢狀、NaN 或 Infinity、不成對的代理字元、JSON 不允許出現的控制字元（U+0000–U+001F 中，JSON 空白以外的字元，例如垂直定位 VT 0x0B、換頁 FF 0x0C；訊息寫出是哪一個），或不是恰好一份 JSON 文件，都算那一行損壞。整份紀錄拒絕，結束碼 2，一行訊息指出第幾行與原因，請人把那一行改回原樣。不會只取重複鍵的最後一個值，也不會因巢狀過深而變成結束碼 3。
  - 紀錄檔以換行字元（LF）分行，每一筆紀錄都以換行字元（LF）結尾。U+2028、U+0085 等其他分行字元可以出現在紀錄的文字裡，不會把一筆紀錄拆成兩行。
  - 只含 JSON 空白（空格、TAB、CR）的行略過，不算一行。其他控制字元不是空白：垂直定位（VT）、換頁（FF）等字元出現在任何地方，自成一行也好、在檔尾也好、後面有沒有 LF 都一樣，都算那一行損壞，整份紀錄拒絕（結束碼 2）。下一筆追加接在它後面就讀不回來，所以在追加之前就停下。
  - 最後一行沒有以 LF 結尾時，不論內容完不完整都拒絕整份紀錄，並指出那一行：內容完整的話，下一筆追加會寫在同一行，兩筆黏成一行，紀錄就壞了；不完整的話是寫到一半中斷。Nexus 不會在追加時自動補上換行，由營運者檢查後在檔尾補上 LF，或把那一行補完。例外：最後一個 LF 之後只有 JSON 空白時不算一行，照常讀取；下一筆追加後，那一行開頭只是多了空白，仍讀得回來。最後一行解析得了 JSON、卻因重複的鍵、不是 UTF-8、巢狀過深等原因被拒絕時，訊息寫出實際原因（補上 LF 也修不好）；解析不了的才說是寫到一半。
  - 封存檔不檢查紀錄的欄位：Nexus 從不依據它做判斷。`archived()` 同樣只以 LF 分行，同樣略過只含 JSON 空白的行，每一行用同樣的嚴格規則讀取；讀不了的一行，或不是 JSON 物件的一行（例如 `123`、`[]`），回報為 `unreadable_line`。
- **寫入前先算寫入後的大小。** 紀錄檔的讀取上限是 64 MiB（恰好 64 MiB 仍讀得了）。每次追加或重寫，都在持鎖之後、改動任何檔案（包括封存檔）之前，先算寫入後紀錄檔的大小；超過 64 MiB 就拒絕（`NexusError`，結束碼 2，一行訊息，說明哪些行可以移到封存），紀錄檔與封存檔都維持原樣，之後的 `status` 照常讀得了。匯入在交付角色之前就先檢查（`FileLedger.room_for`），所以不會交出一個寫不進紀錄的角色；匯出在交出封包之前、`release` 在寫入之前檢查。封存檔寫入時不受這個上限：Nexus 從不讀它，為它擋下寫入會讓匯入因一份證據檔停擺；超過時 `archived()` 會說明要把它移走（輪替）。
- 紀錄壞掉時一律停止（fail closed），並說明原因：最後一行沒寫完（當機或磁碟滿時寫到一半）會指出那一行，請人檢查後補完或刪除；刪除的話，那個封包在過期前可能再被匯入一次。紀錄超過 64 MiB 時不部分讀取；訊息說明只能把「沒有 `event`、也沒有 `home_snapshot_id`、而且 `expires_at` 已過一天以上」的行移到封存，帶有 `event` 或 `home_snapshot_id` 的行一律不能移（它們決定哪份快照還能還原一次）；唯一的例外是 `expires_at` 已過一天以上的 `visitor_departed`：移走它，那個訪客就能從這個部署再離開一次，由營運者決定。
- 封存檔 `nexus-archive.jsonl`：每一批從新的一行開始寫，所以寫到一半中斷（磁碟滿）的那一批只留下一行不完整的內容，重試時不會接在它後面；`FileLedger.archived()` 把那一行回報為 `{"unreadable_line": 行號}`，其餘照常讀出。封存檔寫好、紀錄卻沒重寫成功時（磁碟滿、當機），重試會把同一批再寫一次，檔案裡同一筆紀錄可能出現兩次（整批或前半）；`archived()` 每筆只回傳一次（第一次出現的位置）：每筆紀錄都帶自己的時間與 id，完全相同的兩行就是同一筆寫了兩次。Nexus 從不讀封存檔，營運者隨時可以把它移走（輪替），下一次封存會開新檔。讀取失敗（不是私有、超過 64 MiB、讀不到）時，`archived()` 報 `NexusError` 並說明。
- 未簽章的封包只在明確的開發模式（`--allow-unsigned`）接受。開發模式下，有簽章但簽章不符的封包仍然拒絕。
- 簽章與驗章需要 `cryptography`（`pip install "theseed-nexus[sign]"`）。沒裝時，需要簽章或驗章的路徑一律失敗並說明，不會退回成「不驗」。
- 私鑰檔權限 0600、所在目錄 0700（Windows 用只給本人的 ACL，盡力而為）。`keygen` 遇到已存在、但別人有權限的目錄時不寫入，並提示 `chmod 700` 或改用新目錄。其他人可讀的私鑰檔不會被使用。私鑰永遠不印出。
- 信任清單決定信任哪些金鑰：在 POSIX 上，擁有者不是本人（或 root）、或群組／其他人可寫的信任清單不會被使用。清單路徑是使用者自己指定的，路徑中的符號連結照常跟隨。
- 信任清單與金鑰檔的格式版本必須是整數 `1`（YAML 的 `true` 不算）。

---

## 來回規則

**離開時（匯出）**

- 本地技能換回它代表的標準技能域，數值照舊（不除以倍率，避免灌水）。沒有對應技能域的本地技能不出現在 `skills`。
- 目前暫停的技能域原樣放進 `suspended_skills`。
- 封包寫明目標世界 `target.world_id`（也可以指定部署 `target.deployment_id`），並且一定有效期：預設 7 天，最多 30 天。
- 這個**部署**是角色的原世界、角色就在家時（角色身上沒有 `home`：在家的角色不帶 `home`，還原成功時就拿掉了）：做新的 `home` 快照，內容是本地技能、暫停技能、保管參照，用本部署金鑰封存（`home.seal`），並在本部署的紀錄寫一筆 `home_sealed`（角色、快照 id、封存時間、部署與金鑰、匯出的封包 id、目的地與封包的 `expires_at`）。這筆紀錄寫好才交出封包。角色從這一刻起「外出中」（見下方）。
- 角色只是來訪時（包括 `home` 是同一個世界的**另一個部署**）：原封不動帶著原本的 `home`，不會蓋掉它。
- 角色身上帶著**本部署**的 `home` 時也一樣：那是沒有在這裡還原的副本（以 `--as-visitor` 匯入的，角色上有 `imported_as_visitor: true` 標記；或那份快照之後已還原、已放棄），不是本部署保留的那個角色。它以訪客身分帶著原本的 `home` 離開，不封新快照：封了的話，副本回來時會以 `returned_home: true` 蓋掉原世界保留的角色（例如把 950 倒回 565），而保留的角色也會被標成外出中。帶著的那份舊快照永遠不能再還原，所以它回來時仍是 `home_not_restorable`。選擇「當訪客帶走」而不是拒絕，是因為營運者已明確讓這份副本以訪客身分進來，訪客本來就可以離開；拒絕會讓它永遠出不了門。不論有沒有標記，有簽章的匯出都需要紀錄目錄：只有紀錄知道它帶的快照是否還在外面（還在外面就是 `away`），也由紀錄記下它離開；標記只決定不封新快照。給了紀錄目錄時，有簽章的訪客匯出寫一筆 `visitor_departed`（含寫它的部署 `deployment_id`），在角色以訪客身分再次匯入**這個部署**之前，這個部署不再匯出它（`departed`，訊息寫明是哪個部署記的），一次來訪只送出一份。
- 一次來訪屬於一個部署：訪客的匯入紀錄寫下接收它的部署（`deployment_id`），紀錄依「角色 × 部署」分開記到場與離開（`Ledger.presence`）。別的部署匯入這個訪客，不會解除這個部署的離開紀錄。例如 wr-main、wr-second、wr-third 共用紀錄目錄：wr-main 的角色到 wr-second，wr-second 送它到 wr-third。wr-third 匯入之後，wr-second 仍不能用同一次來訪再匯出（`departed`）；wr-third 可以接著送它上路（包括送回 wr-main 還原）。反過來 wr-main → wr-third → wr-second 也一樣。角色之後再以訪客身分匯入 wr-second（新的一次來訪），wr-second 才能再送它走。
  - 未簽章的匯出沒有部署：任何一個部署的離開紀錄都擋它（`departed`）。
  - 沒有 `deployment_id` 的到場或離開紀錄只有開發中間版本寫過，整份紀錄會被拒絕（見「信任模型」的紀錄格式），不會猜它屬於哪個部署。不認得的 `event` 也一樣：就算帶著 `imported_at`、`deployment_id` 或 `home_snapshot_id`，也不會被當成到場或還原。
- 給了紀錄目錄時，不論角色身上的 `home` 寫的是哪裡，角色在本部署外出中就拒絕（`away`）。唯一的例外是同一個世界的幾個部署**共用**一個紀錄目錄時：角色從另一個部署外出、身上帶的正是它外出時那份快照（快照 id、部署、金鑰、封存時間都一致），而且這次匯出有簽章，它是途經的訪客，可以離開（之後回到封存它的部署才還原）。未簽章的匯出沒有部署，不算「另一個部署」，一律拒絕。
- 角色的技能代表超過 256 個技能域、或暫停技能域超過 256 個（封包與它封存的快照的上限），封包做不出來：拒絕（`unexportable`，結束碼 1），不封快照、不記錄，訊息說明哪一項超過。角色本身格式正確，只是出不了門，所以不算格式錯誤（暫停技能域超過 768 個才不再讀下去，當成格式錯誤，結束碼 2；768 個仍是 `unexportable`，結束碼 1）。例如角色回家時原世界的設定檔比出發時多對應了一個技能（見「進入時」），要等設定檔或角色的技能改過才能再出門。
- 封包帶上這個世界的夥伴宣告（`origin.partners`，見「新技能（夥伴世界）」）。

**進入時（匯入）**

- 不是原世界：每個技能域依目標世界的設定換算。
  - 被暫停（設定檔的 `suspend`，或世界包 `ruleset.magic_system: none` 時的 magic 分類）→ 放進暫停技能，數值不變。
  - 有對應 → 換成本地技能，`數值 × 倍率` 四捨五入，不超過 `cap`。
  - 沒有對應、或不是已知的技能域 → 也放進暫停技能，不刪除。
  - `home` 原樣帶著，給下一次匯出用。
- 回到原世界：以下全部成立才用快照還原本地技能與暫停技能（並帶回進步，見「進步帶回」），報告的 `returned_home` 是 `true`。
  1. `home.world_id` 等於目標世界，封包有有效簽章，`home.deployment_id` 等於本部署的 id（`--deployment`、`deployment_id`，匯入時必填）：只有封存快照的那個部署能還原。
  2. `home.seal` 由信任清單中可代表該世界的金鑰簽出。
  3. 本部署紀錄裡，這個角色最新的一筆 home 紀錄就是這份快照的 `home_sealed`，而且封存時間、部署、金鑰都一致。
  - 還原時寫一筆紀錄（送來的世界、部署與金鑰 `origin_world`、`origin_deployment`、`origin_key_id`，以及快照的封存時間），之後這份快照就算「已還原」，不再使用，角色也不再外出中。
  - 營運者放棄過的快照（`seed nexus release`）不用。
  - 比較舊的快照永遠不用：S1 外出後被放棄、再匯出 S2，不論 S1、S2 的回程封包哪個先到，S1 的回程封包在原部署一律被拒絕（`home_not_restorable`），營運者明確選 `--as-visitor` 時才當訪客換算。所以重放舊封包不能把角色倒回舊的數值。
  - 本部署沒有紀錄的快照（別的部署封存的，或紀錄遺失）也不用。
- 角色的原世界是本部署、快照卻不能還原時（上面任一條不成立），預設**拒絕**（`home_not_restorable`）：存檔層手上已經有這個角色，這個封包會用一份舊的或無法擔保的副本蓋掉它（例如 `release` 之後才到的回程封包，會把原世界已練到 950 的劍術蓋回 565）。營運者確定要的話，可以明確改當訪客匯入（`--as-visitor`、`as_visitor=True`）：照一般規則換算，報告的 `imported_as_visitor` 是 `true`，`home` 欄寫明原因；這個結果不能寫回原世界保留的角色。
  - 以訪客身分匯入的角色帶著 `imported_as_visitor: true` 標記與原本的 `home`；之後從這裡匯出時，它是訪客，不封新快照（見「離開時」）。
  - 「原世界是本部署」的判斷：`home.world_id` 是本世界，而且 `home.deployment_id` 等於本部署的 id。所以**每次匯入都必須給本部署的 id**（`--deployment`；函式的 `deployment_id`）：沒給時不驗證、不交付、不記錄，結束碼 2，訊息說明要填的是本部署金鑰建立時的 id（`seed nexus keygen --deployment`，也是金鑰的 `deployment_id`）。不再從紀錄推測：幾個部署共用一個紀錄目錄時，紀錄裡也有別的部署封存的快照，推測會在錯的部署還原。
  - `home` 是同一個世界的另一個部署時，角色在這裡是訪客，照一般規則換算，不拒絕。
- 報告一律有 `still_away`：匯入之後角色是否仍外出中（以訪客身分匯入一個外出中的角色時是 `true`；共用紀錄目錄時，是指從封存它的那個部署外出中）。角色的 `home` 是本世界的另一個部署（不是 `--deployment` 給的這個）、而且仍外出中時，指令在標準錯誤印一行提醒：它被當成訪客；如果本部署其實就是那個部署，就是 `--deployment` 打錯了（封包已記錄，不能再匯入）。`home` 就是本部署時（例如 `--as-visitor` 匯入舊封包）不印。不論是否外出中，報告的 `home` 欄都寫明 `home` 是本世界的哪個部署、為什麼這裡不還原。
- 訪客匯入前先確認換算後的角色下一次匯出得了：技能代表的技能域、暫停技能域各不超過封包上限 256 個。例如帶著 256 個暫停技能域的角色進入無魔法世界，魔法技能再被暫停，就是 257 個，下一次匯出一定被拒絕：這種封包在匯入時就拒絕（`unexportable`），不交付、不記錄，訊息說明哪一項超過。
- 回到原世界、快照還原成立時**不因此拒絕**：角色就在家，還原一定成功。例如出發時 257 個原生技能只有 256 個對應技能域（封包合法、快照保存全部 257 個），旅途中原部署的設定檔多對應了一個，還原後的角色就代表 257 個技能域。這時報告的 `warnings`（一律有，平常是空清單）寫明它出不了門，指令在標準錯誤印出 `warning:`；超限只影響之後的匯出（`unexportable`，見「離開時」）。回到原世界時新技能（夥伴世界）不會加到超過這個上限。
- 報告的保管參照只有回到原世界時才列出 `home_vault_ref`；在別的世界，home 區塊只是帶著，不讀進報告。
- 外觀：超出目標範圍的數值夾到範圍內，原值記在角色的 `appearance_original` 與報告的 `appearance_clamped`。
- 報告列出：信任等級、換算明細、新暫停的技能域與原因、外觀夾值、保管參照（`origin_vault_ref`、`home_vault_ref`）、不轉移的項目；回到原世界時另有 `returned`（見「進步帶回」）。

### 外出中（原世界鎖定）

- 原世界做了有簽章的匯出（封存並記錄了快照）之後，角色就是「外出中」。判斷方式：本部署紀錄裡這個角色最新的一筆 home 紀錄是 `home_sealed`。
- 外出期間，原世界拒絕再次匯出同一個角色：`ExportRefused`，原因代碼 `away`，指令結束碼 1。檢查與記錄在同一把鎖內完成，同時兩個匯出只會成功一個。未簽章的開發用匯出，只要給了紀錄目錄，也一樣檢查。角色身上的 `home` 指向別的世界時也檢查（受信任的世界可以為同一個 `avatar_id` 簽一個指向自己的 `home`，那份副本仍然出不了門）。
- 外出在兩種情況下結束：
  1. 角色帶著這份快照回到原世界，還原成功。
  2. 原世界營運者明確放棄：`seed nexus release AVATAR_ID --ledger DIR --deployment ID`（函式 `release_avatar(ledger, avatar_id, deployment_id=...)`）。紀錄寫一筆 `home_released`，這份快照從此不能還原；角色可以再匯出，封一份新的快照。角色外出時帶走的封包若還沒過期，`release` 的輸出（`packet_still_valid: true`）與標準錯誤的提醒會說明：目的地世界在過期前仍可能匯入它，角色就會同時在兩邊。
- `release` 是精確的：只處理 `--deployment` 這個部署自己記下、仍在生效的事件，別的部署（共用紀錄目錄時）寫的紀錄一律不動。
  - 本部署封存、角色仍外出中的快照（`home_sealed`）→ 放棄（`home_released`）。
  - 本部署記下的訪客離開（`visitor_departed`）→ 撤銷（`visitor_released`），訪客可以再離開。
  - 例如 wr-main 與 wr-second 共用紀錄目錄：wr-main 的角色外出到 wr-second，wr-second 送它回家時封包沒送出去。在 wr-second 執行的 `release --deployment wr-second` 撤銷的是 wr-second 的 `visitor_departed`，不會動到 wr-main 的 `home_sealed`：角色仍從 wr-main 外出中，回程封包照常在 wr-main 還原。
  - 兩件都在生效時（以 `--as-visitor` 匯入的副本已離開，之後原世界保留的角色也外出了），要用 `--packet PACKET_ID`（函式的 `packet_id`）指定撤銷哪一次匯出；沒指定就報錯，並列出兩個封包 id。給了 `--packet` 就只處理那一次匯出留下的事件。
  - 本部署沒有可以撤銷的事件時，回報錯誤（結束碼 2），訊息列出紀錄裡別的部署記下的事件，並說明只有記下它的部署能撤銷。
  - `--deployment` 是營運者**自稱**的，不用金鑰證明。它防的是誤操作（在 wr-second 撤銷到 wr-main 的快照），不防能寫紀錄目錄的另一個人：那個人本來就能直接改紀錄檔。
- 還原紀錄（快照回家）不算訪客「到場」：副本離開後，原世界保留的角色外出又回家，副本的離開紀錄仍然有效，副本不能因此再被送出一次；只有副本再以訪客身分匯入這裡才算到場。
- 回到原世界但沒有還原（例如封包未簽章、快照不是這個部署封存的）時，匯入被拒絕（`home_not_restorable`），外出不會結束；要由營運者判斷後放棄。
- 查詢：`seed nexus status AVATAR_ID --ledger DIR`，或函式 `is_away(ledger, avatar_id)`、`away_status(ledger, avatar_id)`（外出中時回傳封存時間、目的地世界、快照 id、匯出的封包 id，以及那個封包的 `expires_at`；`status` 另列 `packet_expires_at` 與 `packet_expired`）。紀錄目錄不存在時是錯誤，不會建立。「外出中不能遊玩」屬於存檔層，見「存檔整合接點」。
- 指令匯出時，紀錄寫好後才印出封包；印出失敗（例如管線關閉）時，指令讀回紀錄（函式 `pending_export`），照實說明這次匯出記下了什麼：封存了快照、角色外出中；或記為訪客離開（例如副本帶著本部署的 `home` 離開時，角色並沒有外出中）。訊息給出正好撤銷這一次匯出的指令 `seed nexus release AVATAR_ID --ledger=DIR --deployment ID --packet PACKET_ID`，可以原樣貼上執行，之後再匯出即可：
  - 路徑寫成 `--ledger=DIR` 一個參數，所以以 `-` 開頭的路徑（例如 `-state`）不會被當成選項；`avatar_id` 以 `-` 開頭時放在最後的 `--` 之後。
  - 依平台加上引號：POSIX shell 用單引號；Windows 用命令提示字元認得的雙引號，含空白，或命令提示字元自己會解讀的 `&`、`|`、`<`、`>`、`^`、`(`、`)` 的參數都加（例如 `"--ledger=C:\Seed&Data\ledger"`）。
  - 印出的一行放不下原樣的路徑時，不把路徑放進指令：路徑含控制字元（例如 Tab；印出時會變成 `\t` 這種跳脫寫法，貼上就成了另一個路徑），或在 Windows 上含 `"`（命令提示字元會把它當成引號結束，後面的 `&` 等字元就落在引號外）或 `%`（例如 `C:\Data\%SAVE%`）。這時指令寫成 `--ledger=DIR`，後面註明 `DIR` 是哪個路徑，請營運者自己輸入。路徑以 JSON 字串顯示：反斜線一律寫成 `\\`，Tab 寫成 `\t`，其他印不出來的字元寫成 `\uXXXX`；所以兩條不同的路徑不會印成一樣（只做跳脫的話，Tab 與字面上的 `\t` 會印成同一個樣子）。其他參數都是格式受限的 id，不會有這種情況。
  - Windows 的引號是給命令提示字元（cmd.exe）的。命令提示字元在雙引號內仍會展開 `%VAR%`，請勿在這裡直接填回含 `%` 的原值。可在 PowerShell 用單引號包住整個參數，例如 `'--ledger=C:\Data\%SAVE%'`。PowerShell 在雙引號內仍會展開 `$` 開頭的變數、`$(...)` 與反引號。路徑含 `%`、`$` 或反引號時，先檢查再執行。

### 進步帶回

快照還原成立時（上面三個條件，而且回程封包有簽章、受信任），每個原生技能這樣決定：

```
換算值 = min(回程封包 skills 裡該技能域的值 × 原世界設定檔對該技能域的倍率，四捨五入（ROUND_HALF_UP，0.5 進位）到整數, cap)
採用值 = max(快照值, 換算值)
```

也就是 `採用值 = max(快照值, min(回程值 × 倍率（四捨五入）, cap))`：在外面練強帶回來，練弱或沒練不會倒退。倍率計算一律在套件自己的 `decimal` context（28 位精度、`ROUND_HALF_UP`）裡做，呼叫端改了 `decimal.getcontext()` 的精度或捨入方式都不影響結果。

- 方向與一般匯入相同：標準技能域的值乘上原世界的倍率，換成原世界的本地技能。不會除以倍率（那會灌水）。所以在外面沒有進步時，換算值不會超過快照值，結果就是快照。
- `cap` 只限制帶回來的值；快照值本身高於 `cap` 時照舊保留，不會被壓低。
- 設定檔可以逐技能域關閉回流：在 `map` 項目加 `returns: false`，該技能域一律用快照值。預設允許。要關閉一個靠 `default_ratio` 同名保留的技能域，就把它明確列進 `map`。
- 不帶回的情況（採用快照值，報告寫明原因）：沒有對應技能域的原生技能；回程封包把該技能域放在暫停技能、或根本沒帶；原世界自己暫停的技能域；設定檔已不再把該技能域對應到這個技能。
- 暫停的技能不會因外出而成長：原世界的暫停技能（`native_suspended`）一律照快照還原，即使角色在別的世界把它練高了。
- 在外面新學、但原世界快照裡沒有對應原生技能的技能域，預設不加進來；兩個世界互相宣告為夥伴時才加，見下一節。
- 報告的 `returned`：`skills` 列每個原生技能的 `domain`、`snapshot`（快照值）、`converted`（換算值；沒有換算時是 `null`）、`adopted`（採用值）與說明；`suspended` 列每個暫停技能的快照值與採用值；`added` 列加進來的新技能（`domain`、`carried`、`converted`、`adopted`）；`not_taken` 列沒帶回的技能域，每個寫 `carried`（帶回的值）與 `note`（原因）；`partners` 寫兩邊是否宣告、是否成立。
- 只有快照還原成立時（`returned_home: true`）才有 `returned`；不是原世界時照一般規則換算，沒有 `returned`。

### 新技能（夥伴世界）

玩法決定：在外面學到、原世界沒有的技能預設不帶回，除非兩個世界互相宣告支援對方。

- **宣告放在世界包**：`world-pack.yaml` 的 `nexus_compatibility.partners: [<world_id>, ...]`（最多 64 個、不重複、不含自己）。選世界包而不是轉換設定檔，因為夥伴關係是「這個世界」對「那個世界」的承諾，同一份轉換設定檔可以給很多世界共用。
- **對方的宣告必須在簽章範圍內**：匯出時，匯出世界把自己的 `partners` 寫進封包的 `origin.partners`。這個欄位和封包其他內容一起被簽章，所以原世界讀到的是對方世界（簽回程封包的那個世界）自己的宣告，不是原世界這邊的設定，也不是途中任何人改過的版本；改了它，簽章就不符（`bad_signature`），整個封包被拒絕。
- **兩邊都成立才帶回**：快照還原成立（所以回程封包已簽章、受信任），而且
  1. 原世界的 `partners` 有回程封包的 `origin.world_id`；
  2. 回程封包的 `origin.partners` 有原世界的 `world_id`。
- 成立時，原世界快照沒有對應原生技能的每個技能域，依原世界設定檔換算後加進角色：`min(回程值 × 倍率（四捨五入）, cap)`。以下情況仍然不加，列進 `not_taken` 並寫原因：原世界設定檔不認得的技能域；原世界暫停的技能域（含 `magic_system: none` 的 magic）；原世界快照裡以暫停狀態保存的技能域（暫停的技能不因外出成長）；沒有本地技能對應；`returns: false`；對應到的本地技能已經由快照還原（它走自己的技能域）；角色已有 512 個技能。
- 不成立時（只有一邊宣告、宣告的 world_id 不對應、或都沒宣告），照預設不加，`not_taken` 的 `note` 寫明是哪一邊沒有宣告。
- 回程封包以暫停狀態帶回的技能域（簽回程封包的世界把它暫停，例如經過無魔法世界的治癒魔法），不論是否夥伴都不加，也列進 `not_taken`（`carried` 是暫停中的值，`note` 寫明以暫停狀態帶回）；原生技能的技能域除外，它在 `skills` 那一列已經寫了「照快照還原」。
- 加進來之後角色的技能會代表超過 256 個技能域（封包上限）時不加，列進 `not_taken`：加了，角色就再也匯出不了。
- 「對方世界」指**簽回程封包的那個世界**。角色從 A 出發、經過 B、從 C 回到 A 時，看的是 A 與 C 的宣告：C 簽了回程封包，進步與新技能的數值是 C 說的。
- 同一個世界的另一個部署不能是自己的夥伴（`partners` 不能含自己），所以從同一個世界的另一個部署回來時，新技能不加。
- **信任關係的含義**同上一節：原世界宣告某個世界為夥伴，就是接受那個世界說角色學會了什麼新技能，數值仍受自己設定檔的倍率與 `cap` 限制。

**信任關係的含義。** 回程封包由受信任的世界簽章，進步的數值是那個世界算出來的。原世界信任哪把金鑰，就接受那個世界說角色學到了什麼，只受自己設定檔的倍率與 `cap` 限制。不信任某個世界的進步，就不要把它的金鑰放進信任清單；只想收某些技能域的進步，就把其他技能域設成 `returns: false`。

---

## 已知限制

- **其他受信任世界可以搶先用掉快照（拒絕服務，不是竊取）。** 拿得到 home 區塊的不只角色去過的世界：封包檔是明文，持有封包檔的人都可以把它交給任何一個受信任的世界。若原世界信任那個世界的金鑰，那個世界可以把這個區塊放進自己簽的、目標為原世界的封包，先送回原世界。原世界會還原一次：快照是角色離開時的數值；加上「進步帶回」，那個世界也能聲稱角色進步了，但它本來就能為任何角色簽出任意的換算數值，這沒有增加它的能力，而且仍受原世界的倍率與 `cap` 限制。之後玩家真正回家時，快照已用過，回程封包被拒絕（`home_not_restorable`），營運者可以改當訪客匯入（換算）。協定層擋不住這件事，因為合法的回程本來就可能經過別的世界，簽回程封包的不一定是角色當初去的那一個。減輕方式：快照必須是最新一份、角色 id 與紀錄一致，才會被用；還原紀錄記下送來的世界、部署與金鑰（`origin_world`、`origin_deployment`、`origin_key_id`）以及快照的封存時間；它被取代後移到封存檔 `nexus-archive.jsonl`，不會刪掉，營運者可以查出是誰，並把那把金鑰從信任清單移除。
- **home 區塊對途經世界是明文。** 原生技能與保管參照沒有加密，途經世界看得到（但不會套用）。需要保密的話，要另外做加密，這一版沒有。
- **只寫目標世界、不寫部署時，同一個世界的每個部署各自可以匯入一次。** 一個世界有多個部署、各自有紀錄時，匯出要用 `target.deployment_id` 指定部署，或讓那些部署共用同一個紀錄目錄。
- **快照只在封存它的那個部署還原。** 紀錄是每個部署各自的；到同一個世界的另一個部署時，那裡是途經，帶著原部署的 `home` 走、不蓋掉它，之後回到原部署才還原。幾個部署**共用**一個紀錄目錄時也一樣：紀錄本身分不出是哪個部署在匯入，所以每次匯入都必須給 `--deployment`；不是封存它的部署，就不還原、不解除外出、保留 `home`。`--deployment` 打錯（寫成不存在的部署）時，回到原部署的封包會被當成訪客匯入並記錄，不能再匯入；角色仍外出中，只能 `release`。指令會印提醒（見「進入時」），但無法替營運者判斷 id 是否打錯。
- **外出鎖與快照以紀錄目錄為界。** 同一個部署若用兩個不同的紀錄目錄匯出，第二個目錄不知道第一份快照，可以再封一份（兩份快照都只能在自己的目錄還原一次）。匯出與匯入一律給同一個目錄；查詢類操作不建立目錄，打錯路徑會報錯而不是回答「不在外出中」。
- **紀錄以 `avatar_id` 為鍵，不分角色來自哪個世界。** 受信任的世界送來一個訪客，`avatar_id` 恰好與本部署某個外出中的角色相同時，這個訪客在這裡匯出會被 `away` 拒絕，`still_away` 也是 `true`，直到本部署的角色回家。只卡住那個訪客；本部署角色的封存、還原、放棄只看 home 紀錄，不受影響。
- **`--deployment` 是自稱。** `import` 與 `release` 只比對營運者給的部署 id，不需要那個部署的金鑰。共用紀錄目錄時，它防的是誤操作，不防能寫這個目錄的另一個人（那個人本來就能直接改紀錄檔）。
- **受信任的世界可以為任何 `avatar_id` 簽 `home`。** 它可以簽一個 `home` 指向自己、但 `avatar_id` 與某個原世界角色相同的封包。原世界匯入時把它當訪客（`home` 不是這裡）；匯出時，只要給了紀錄目錄，角色在本部署外出中就一樣拒絕。這是「受信任的世界可以簽任意封包」的既有限制，不能靠協定擋住；不信任就不要把它放進信任清單。
- **途經世界不給紀錄目錄時，匯出不受限制。** 給了紀錄目錄，一次來訪只送出一份（`departed`）；不給時，同一個角色可以從途經世界簽出多份帶同一快照的封包送往不同世界。原世界只會還原一次（其他的被拒絕或只能當訪客），所以不會灌水也不能回滾，但角色會在外面被複製。存檔層在匯出後必須讓角色離場（見「存檔整合接點」）。
- **封包還有效時 `release`。** 放棄後原世界可以再封一份快照；原來的封包在過期前仍可能被目的地匯入，角色就同時在兩邊。`status` 與 `release` 會顯示封包的 `expires_at` 並提醒；要避免就等封包過期再放棄。
- **時鐘大幅倒退，或先往前跳再跳回。** 過期超過 1 天的匯入紀錄會被清掉；若主機時鐘之後倒退超過 1 天，那個封包可能被當成未過期再匯入一次。時鐘先往前跳超過 31 天、在那段期間有匯入或原世界匯出（清理會寫回檔案），再跳回正確時間，也是同一種情況。
- **紀錄的大小上限。** 清理在讀進紀錄之後才做，讀取有 64 MiB 上限。紀錄保留每個出過門的角色最新的一筆 home 紀錄，以及每個送走它的部署各自最新的一筆離開紀錄（一筆約 400 位元組，約 16 萬筆），加上 31 天內的匯入。真的超過上限時（受信任的簽章者大量送件，或角色極多），匯入與匯出會停止並說明哪些行可以移走，要由營運者處理。寫入也不會讓紀錄超過上限：會超過的那一筆在寫入前就被拒絕，紀錄維持原樣、仍讀得了。
- **舊金鑰要留在信任清單上，直到它封存的快照都回來。** 回程時，原世界用自己的信任清單驗 `home.seal`。換了金鑰、把舊金鑰從清單拿掉之後，舊金鑰封存、還在外面的快照都驗不過：回程一律 `home_not_restorable`，角色一直外出中，只能 `release` 後以 `--as-visitor` 匯入，在外面的進步全部失去。換金鑰時，舊金鑰保留在清單上，直到它封存的快照都回來（或都已放棄、封包都已過期）再移除；`status` 列出外出中角色的封包何時過期。這是營運者自己造成的阻斷，外部無法觸發。
- **金鑰目錄的上層目錄不檢查。** `read_key` 檢查金鑰檔與它所在的目錄。上層目錄若別人可寫，別人可以把金鑰目錄換成本人的另一個目錄，但換不成他自己的（擁有者不是本人會被拒絕）。

---

## v1 相容

- v1 封包沒有簽章，`integrity_hash` 只是摘要，不能證明來源。
- 匯入 v1 封包視為未簽章的舊版：只在開發模式接受，報告標記 `legacy v1 (development mode)`；摘要仍會重算，不符就拒絕；同一個 v1 封包不能匯入兩次。
- v1 的技能名稱若不是標準技能域，以暫停狀態保存。
- v1 封包的 `target_world` 是 v1 轉換器的目標設定檔名稱，不是世界 id。開發模式只把它匯入 `world_id` 或 `conversion_profile` 與它相同的世界，否則 `wrong_target`。v1 封包沒有任何時間，所以不檢查效期；它的重放紀錄（`legacy_integrity`）也不會被清。`verify` 的報告標明 `target_checked: false`、`expiry_checked: false`。
- 舊指令保留並標為舊版：`python scripts/nexus_convert.py --test | --demo`、`seed nexus --test | --demo | --convert AVATAR.json --target PROFILE`、MCP 的 `nexus_convert` 工具（它的 `target_profile` 選項由伺服器內部的 `nexus_profiles()` 列出，那不是一個工具）。它們仍產出 v1 封包，輸出與 main 逐位元組相同：v1 的對照表照 main 原樣寫在程式裡（`theseed.nexus.convert.WORLD_PROFILES`），不從設定檔產生，也不讀任何檔案，所以設定檔損壞或遺失不影響它們。v2 設定檔整類暫停 magic，v1 只暫停表上列的技能、其他技能一律同名保留 0.80，兩者本來就不同；`legacy_v1: true` 的三個設定檔是同一批世界的 v2 版本，測試確保它們與 v1 表在共同的項目上一致，並逐位元組比對 v1 輸出與 main 的實作（`sdk/python/tests/test_nexus_v1_main.py`）。

---

## 指令

```bash
seed nexus keygen --keys KEYDIR --deployment mw-main --world mistweir-example > trust-entry.yaml
seed nexus trust-entry --key KEYDIR/<key_id>.key --world mistweir-example     # 重印信任清單項目（只有公鑰）
seed nexus export character.json --pack path/to/pack --key KEYDIR/<key_id>.key --ledger STATE_DIR \
    --target-world winged-realm [--target-deployment wr-main] [--expires-in 24] > packet.json
seed nexus verify packet.json --trust trust.yaml [--world winged-realm [--deployment wr-main]]
seed nexus import packet.json --pack path/to/target-pack --trust trust.yaml --ledger STATE_DIR --deployment wr-main \
    [--as-visitor]
seed nexus status AVATAR_ID --ledger STATE_DIR       # 角色是否外出中、哪個部署封存、帶走的封包何時過期
seed nexus release AVATAR_ID --ledger STATE_DIR --deployment wr-main [--packet PACKET_ID]
                                                     # 營運者撤銷本部署的一次匯出：放棄快照，或撤銷訪客的離開紀錄
```

- `keygen` 印出的信任清單項目由 YAML 序列化器寫出，再讀回檢查：`123`、`yes`、`2026-12-19` 這類 id 會加引號，讀回仍是同樣的文字。私鑰寫好、項目卻沒印出來時（例如管線關閉），訊息會給出 `seed nexus trust-entry --key ... --world ...` 這行指令，從金鑰檔重印項目；金鑰路徑寫成 `--key=PATH` 一個參數，路徑含空白等字元時已依平台加上引號（POSIX shell 用單引號；Windows 用雙引號，含 `&`、`|`、`<`、`>`、`^`、`(`、`)` 的也加），可以直接貼上執行；路徑含控制字元（或在 Windows 上含 `"`、`%`）時寫成 `--key=FILE`，並註明 `FILE` 是哪個路徑（以 JSON 字串顯示，同「外出中」）。Windows 的引號是給命令提示字元的：路徑含 `%`（命令提示字元）、`$` 或反引號（PowerShell）時，請先檢查再執行（見「外出中」）。一把金鑰最多代表 256 個世界：`--world` 超過時 `keygen` 與 `trust-entry` 都以結束碼 2 拒絕，`keygen` 不寫入金鑰。
- `export` 一定要給 `--target-world`，`--key` 與 `--unsigned` 二選一。`--expires-in` 以小時計，預設 168（7 天），最多 720（30 天），至少 1 秒（封包時間以整秒記，不到 1 秒的效期會讓 `expires_at` 等於 `exported_at`，匯出前就拒絕）。角色的原世界就是這裡時，有簽章的匯出要給 `--ledger`（本部署的紀錄目錄，也就是 `import` 用的那個），快照才記得住、之後才能還原；角色在外出中時拒絕（`away`）。
- `verify` 沒給 `--world` 時不比對目標世界：報告的 `target_checked` 是 `false`，標準錯誤另印一行提醒。
- `import` 的 `--deployment` 必填：本部署的 id（金鑰建立時 `keygen --deployment` 給的那個）。封包指定了部署時要相符；也決定角色的原世界是不是本部署（只有封存快照的部署會還原）。沒給時結束碼 2，什麼都不驗、不記錄。報告的 `warnings` 不是空的時（例如還原後出不了門），每一則在標準錯誤印成一行 `warning:`。`--as-visitor` 只用在 `home_not_restorable` 的情況：營運者明確要把這個角色當訪客匯入（結果不能寫回原世界保留的角色）。`import` 先把角色與報告完整印出（先確認輸出寫得出這些字元），成功後才寫入紀錄：輸出失敗時不留紀錄，同一個封包排除問題後可以再匯入。若印出後寫紀錄失敗，訊息會說明「印出的角色沒有記錄，不要使用」，結束碼 3。

結束碼：0 完成；1 拒絕（封包被拒絕，含 `home_not_restorable`、`unexportable`；或匯出時 `away`、`departed`、`unexportable`）；2 請求本身有問題（參數、檔案、沒給 `--deployment`、沒有 `cryptography`、沒有紀錄的查詢、`release` 本部署沒有可撤銷的事件、或兩件都在生效卻沒給 `--packet`）；3 系統錯誤（例如紀錄的鎖等不到、磁碟滿、檔案寫不進去、輸出關閉，或任何未預期的錯誤），只印一行說明，不印 traceback，排除後重試即可（例外情況訊息會說明要先做什麼）。輸出是真的管線、而且讀的一端已關閉時，也是一行、結束碼 3：沒寫出去的輸出會被丟掉，直譯器結束時不會再報錯。每個子指令的 `--help` 都列出這四個結束碼。`export --unsigned` 與 `--allow-unsigned` 只給開發用。

函式介面（`theseed.nexus`）：

```python
world = read_world("path/to/pack")                                   # 世界包與它的轉換設定
packet = export_avatar(character, world, read_key("KEYDIR/k1.key"),  # 簽好的 v2 封包
                       target_world="winged-realm", ledger=FileLedger("STATE_DIR"))     # 來源部署自己的紀錄
# 在目標部署：
result = import_avatar(packet, target, read_trust("trust.yaml"), FileLedger("STATE_DIR"),  # 目標部署自己的紀錄
                       deployment_id="wr-main")                         # as_visitor=True：見 home_not_restorable
result.character, result.suspended, result.report
is_away(FileLedger("STATE_DIR"), "sylph_07")                         # 原世界：角色是否外出中
release_avatar(FileLedger("STATE_DIR"), "sylph_07", deployment_id="wr-main")   # 撤銷本部署的一次匯出（packet_id=...）
pending_export(FileLedger("STATE_DIR"), "sylph_07", packet_id)        # 那次匯出記下、仍在生效的事件（或 None）
```

`Ledger` 介面（自訂紀錄時要實作）：`transaction(*, create=True)`、`seen`、`seen_from`、`latest_home`、`presence`、`prune`、`record`。`presence(avatar_id)` 回傳 `{部署 id: 該部署對這個角色最新的一筆到場或離開紀錄}`（依紀錄的 `deployment_id`；每筆到場、離開與 home 紀錄都有它，缺的話整份紀錄被拒絕，見 `check_record`）。`seen_from(kind, origin_world, origin_deployment, value)` 只在同一個來源匯入過的封包裡查 `packet_id` 或 `nonce`（`LedgerIndex` 已實作，`MemoryLedger`、`FileLedger` 都轉給它）。`create=False` 是查詢：紀錄不存在時要報錯，不能建立任何東西。選填的 `room_for(entry)`：紀錄有大小上限、可能拒絕寫入時實作它，`record(entry)` 會被拒絕時丟出 `NexusError`；匯入在交付角色之前會先呼叫它（`FileLedger` 已實作）。

`import_avatar(..., deliver=callback)`：`callback(result)` 在紀錄的交易內、寫紀錄之前呼叫，呼叫端在這裡交出角色（寫出、存檔）；它丟出例外時不寫紀錄，同一個封包之後可以再匯入。

`now` 參數（測試用）必須是帶時區的 `datetime`；不帶時區的會被拒絕，不會被當成本地時間。

---

## 存檔整合接點

存檔整合（RFC-0003 的玩家層）這次不做，介面已經對齊：

- `export_avatar` 吃「玩家層的角色資料 dict」：只讀 `avatar_id`、`display_name`、`titles`、`appearance`、`appearance_original`、`skills`、`suspended_skills`、`home`、`imported_as_visitor`。其他鍵（貨幣、物品、任務進度……）完全不讀，也不會進封包。
- `import_avatar` 回傳同樣形狀的 dict。訪客（角色的原世界不是這裡）直接寫進目標世界的玩家層。以 `as_visitor` 匯入的副本帶 `imported_as_visitor: true`，存檔層要連同 `home` 原樣保存：它標明這是副本，匯出時不會被當成在家的角色封新快照（沒有標記時 Nexus 改看紀錄）。不論有沒有標記，副本有簽章的匯出都要給紀錄目錄。
- **覆寫既有原世界角色前，必須確認 `result.report["returned_home"]` 是 `true`。** 只有快照還原成立的結果代表「角色回家了」；`returned_home: false` 的結果（例如 `--as-visitor` 匯入的、`imported_as_visitor: true`）一律不能蓋掉原世界保留的角色。Nexus 預設已拒絕這種封包（`home_not_restorable`），這條是給明確選了 `as_visitor` 的呼叫端。
- 保管參照 `origin_vault_ref` 由呼叫端提供（預設 `<world_id>:<avatar_id>`），之後由存檔層決定它指向哪裡。
- **外出中**：Nexus 在紀錄裡標記並拒絕再次匯出；「外出中不能遊玩」由存檔層負責。存檔層在載入原世界角色前問 `is_away(ledger, avatar_id)`（或 `away_status` 取得細節），外出中就不讓它進入遊戲。角色回來還原成功、或營運者 `release` 後，`is_away` 變回 `false`。紀錄目前是獨立的私有目錄（`FileLedger`），接上存檔後可以放在世界存檔目錄底下。
- 只有 `returned_home: true` 時，`result.report["returned"]` 才存在：列出每個技能的快照值、換算值、採用值，新加的技能與沒帶回的技能域及原因，存檔層可以存成給玩家看的紀錄。
- `result.report["still_away"]` 說明匯入後角色是否仍外出中，存檔層不必另外再問。
- `result.report["warnings"]`（清單，平常是空的）：例如還原後角色出不了門（技能域超過封包上限），存檔層可以轉告營運者或玩家；還原本身已經成立。
- **途經世界**：匯出後必須讓角色離場（存檔層刪除或標記），一次來訪只送出一份。給了紀錄目錄時 Nexus 也會擋第二次匯出（`departed`）；沒給時只能靠存檔層。
- Nexus 保證只有原世界紀錄裡最新的那份 `home` 快照能還原，而且最多一次。
