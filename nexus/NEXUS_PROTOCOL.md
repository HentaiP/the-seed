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
5. **來回不失真，進步帶得回來。** 角色離開「原世界」（home）時，原世界把自己的原生技能做成快照並簽章，也記進自己的紀錄；角色從此「外出中」，原世界不再匯出它，直到它回來或營運者明確放棄。其他世界只負責帶著走，不套用。回到原世界、簽章驗證通過，而且這份快照是原世界記錄的最新一份、還沒還原過時，用快照還原；在外面練出來的進步依原世界的轉換設定換算回來，每個技能取較高的一邊。

---

## 轉換設定（conversion profile）

世界包在 `world-pack.yaml` 宣告：

```yaml
nexus_compatibility:
  accepts_inbound_avatars: true
  exports_outbound_avatars: true
  conversion_profile: "standard_melee_v1"
```

`conversion_profile` 指向 [`seed/profiles/<id>.yaml`](../seed/profiles/)。規則寫在資料裡，不寫在程式裡。

- id 只能是 `[a-z0-9_]{1,64}`。先檢查 id，再組路徑，所以 id 不能跳出 profiles 目錄；目錄內的符號連結也不跟隨。
- YAML 用安全載入（SafeLoader）：不建物件、不接受錨點與別名、不接受重複鍵。
- 標準技能域清單在 [`seed/profiles/domains.yaml`](../seed/profiles/domains.yaml)。每個技能域屬於一個分類（melee、magic、crafting……），分類用來整類暫停。
- `seed audit --strict`：世界包的 `conversion_profile` 找不到、id 不合格或檔案格式不對，稽核失敗（`## ✗ nexus conversion profile`）。世界包開啟交換（`accepts_inbound_avatars` 或 `exports_outbound_avatars` 不是 `false`；沒寫視為開啟）卻沒寫 `conversion_profile`，或 `world_id` 不符合 `[a-z0-9][a-z0-9_.-]{0,63}`，也一樣失敗：嚴格稽核通過的世界包，`export` 與 `import` 一定讀得了。兩個開關都是 `false` 時不需要轉換設定。
- 格式不對一律是 `ProfileError`，不會默默當成別的值，也不會變成 `TypeError` 中止稽核。例如 `suspend.domains: false`、`map: null` 不會被當成空的；`domains.yaml` 的 `category: [melee]` 會被拒絕。欄位沒寫才用預設值。
- 一個 `map` 項目不能把別的技能域換成某個技能域靠 `default_ratio` 同名保留的名字（例如在 `default_ratio: 0.85` 下把 `one_handed_sword` 對應到 `cooking`）：兩個技能域會變成同一個本地技能，再匯出時熟練度會算到錯的技能域上。那個技能域自己也列進 `map`、被暫停，或 `default_ratio: null` 時才可以。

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
| `origin` | `world_id`、`deployment_id`、`key_id`：哪個世界的哪個部署、用哪把金鑰匯出 |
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
| `target.world_id` 不是本世界；或封包指定了 `target.deployment_id`，但不是本部署（本部署沒給 id 也算不符） | `wrong_target` |
| 已過期 | `expired` |
| 匯出時間或 home 封存時間在未來（容許 5 分鐘誤差） | `future` |
| `packet_id` 或 `nonce` 已在匯入紀錄中 | `replay` |
| 目標世界不接受匯入 | `closed` |

匯出也有一個拒絕代碼：角色在原世界「外出中」時，原世界不再匯出它（`away`，見「外出中」）。

- 匯入紀錄（ledger）是每個部署私有目錄裡的 `nexus-imports.jsonl`，在排他鎖下讀取、建索引、追加。同一個目錄也記錄這個部署封存的 home 快照（見「來回規則」），所以匯出與匯入要給同一個目錄。被拒絕的封包不留紀錄。
- 紀錄會清掉不再影響判斷的條目：封包過期超過 1 天的匯入紀錄（那個封包在查紀錄之前就會以 `expired` 拒絕），以及被同一角色較新快照取代的封存紀錄。每個角色最新的一筆 home 紀錄一律保留；還原紀錄與放棄（release）紀錄永遠保留，它們是「誰用掉了哪份快照」的證據，數量和角色實際的往返次數一樣，外來的封包加不出來。清理時在同一把鎖下以原子替換重寫檔案，所以紀錄不會一路長到 64 MiB 上限而讓之後的匯入全部停擺。v1 封包（開發模式）沒有效期，它的紀錄不清。
- 紀錄壞掉時一律停止（fail closed），並說明原因：最後一行沒寫完（當機或磁碟滿時寫到一半）會指出那一行，請人檢查後補完或刪除；刪除的話，那個封包在過期前可能再被匯入一次。紀錄超過 64 MiB 時不部分讀取，訊息說明要把哪些行移到封存。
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
- 這個世界是角色的原世界時（角色身上沒有 `home`，或 `home.world_id` 就是這裡）：做新的 `home` 快照，內容是本地技能、暫停技能、保管參照，用本部署金鑰封存（`home.seal`），並在本部署的紀錄寫一筆 `home_sealed`（角色、快照 id、封存時間、部署與金鑰）。這筆紀錄寫好才交出封包。角色從這一刻起「外出中」（見下方）。
- 角色只是來訪時：原封不動帶著原本的 `home`。

**進入時（匯入）**

- 不是原世界：每個技能域依目標世界的設定換算。
  - 被暫停（設定檔的 `suspend`，或世界包 `ruleset.magic_system: none` 時的 magic 分類）→ 放進暫停技能，數值不變。
  - 有對應 → 換成本地技能，`數值 × 倍率` 四捨五入，不超過 `cap`。
  - 沒有對應、或不是已知的技能域 → 也放進暫停技能，不刪除。
  - `home` 原樣帶著，給下一次匯出用。
- 回到原世界：以下全部成立才用快照還原本地技能與暫停技能（並帶回進步，見「進步帶回」），否則照一般規則換算，報告寫明原因。
  1. `home.world_id` 等於目標世界，封包有有效簽章。
  2. `home.seal` 由信任清單中可代表該世界的金鑰簽出。
  3. 本部署紀錄裡，這個角色最新的一筆 home 紀錄就是這份快照的 `home_sealed`，而且封存時間、部署、金鑰都一致。
  - 還原時寫一筆紀錄（送來的世界、部署與金鑰 `origin_world`、`origin_deployment`、`origin_key_id`，以及快照的封存時間），之後這份快照就算「已還原」，不再使用，角色也不再外出中。
  - 營運者放棄過的快照（`seed nexus release`）不用。
  - 比較舊的快照永遠不用：S1 外出後被放棄、再匯出 S2，不論 S1、S2 的回程封包哪個先到，S1 都只走換算。所以重放舊封包不能把角色倒回舊的數值。
  - 本部署沒有紀錄的快照（別的部署封存的，或紀錄遺失）也不用。
- 報告的保管參照只有回到原世界時才列出 `home_vault_ref`；在別的世界，home 區塊只是帶著，不讀進報告。
- 外觀：超出目標範圍的數值夾到範圍內，原值記在角色的 `appearance_original` 與報告的 `appearance_clamped`。
- 報告列出：信任等級、換算明細、新暫停的技能域與原因、外觀夾值、保管參照（`origin_vault_ref`、`home_vault_ref`）、不轉移的項目；回到原世界時另有 `returned`（見「進步帶回」）。

### 外出中（原世界鎖定）

- 原世界做了有簽章的匯出（封存並記錄了快照）之後，角色就是「外出中」。判斷方式：本部署紀錄裡這個角色最新的一筆 home 紀錄是 `home_sealed`。
- 外出期間，原世界拒絕再次匯出同一個角色：`ExportRefused`，原因代碼 `away`，指令結束碼 1。檢查與記錄在同一把鎖內完成，同時兩個匯出只會成功一個。未簽章的開發用匯出，只要給了紀錄目錄，也一樣檢查。
- 外出在兩種情況下結束：
  1. 角色帶著這份快照回到原世界，還原成功。
  2. 原世界營運者明確放棄：`seed nexus release AVATAR_ID --ledger DIR`（函式 `release_avatar`）。紀錄寫一筆 `home_released`，這份快照從此不能還原；角色可以再匯出，封一份新的快照。角色不在外出中時，`release` 回報錯誤（結束碼 2）。
- 回到原世界但沒有還原（例如封包未簽章、快照不是這個部署封存的）時，外出不會結束；要由營運者判斷後放棄。
- 查詢：`seed nexus status AVATAR_ID --ledger DIR`，或函式 `is_away(ledger, avatar_id)`、`away_status(ledger, avatar_id)`（外出中時回傳封存時間、目的地世界、快照 id、匯出的封包 id）。「外出中不能遊玩」屬於存檔層，見「存檔整合接點」。
- 指令匯出時，紀錄寫好後才印出封包；印出失敗（例如管線關閉）時，訊息會說明角色已是外出中、要先 `release` 再匯出。

### 進步帶回

快照還原成立時（上面三個條件，而且回程封包有簽章、受信任），每個原生技能這樣決定：

```
換算值 = 回程封包 skills 裡該技能域的值 × 原世界設定檔對該技能域的倍率，四捨五入（ROUND_HALF_UP，0.5 進位）到整數，不超過 cap
採用值 = max(快照值, 換算值)
```

- 方向與一般匯入相同：標準技能域的值乘上原世界的倍率，換成原世界的本地技能。不會除以倍率（那會灌水）。所以在外面沒有進步時，換算值不會超過快照值，結果就是快照。
- `cap` 只限制帶回來的值；快照值本身高於 `cap` 時照舊保留，不會被壓低。
- 設定檔可以逐技能域關閉回流：在 `map` 項目加 `returns: false`，該技能域一律用快照值。預設允許。要關閉一個靠 `default_ratio` 同名保留的技能域，就把它明確列進 `map`。
- 不帶回的情況（採用快照值，報告寫明原因）：沒有對應技能域的原生技能；回程封包把該技能域放在暫停技能、或根本沒帶；原世界自己暫停的技能域；設定檔已不再把該技能域對應到這個技能。
- 暫停的技能不會因外出而成長：原世界的暫停技能（`native_suspended`）一律照快照還原，即使角色在別的世界把它練高了。
- 在外面新學、但原世界快照裡沒有對應原生技能的技能域不會加進來，報告的 `not_taken` 列出它們。
- 報告的 `returned`：`skills` 列每個原生技能的 `domain`、`snapshot`（快照值）、`converted`（換算值；沒有換算時是 `null`）、`adopted`（採用值）與說明；`suspended` 列每個暫停技能的快照值與採用值；`not_taken` 列沒帶回的技能域。
- 只有快照還原成立時才套用；不是原世界、或快照不能用時，照一般規則換算，沒有 `returned`。

**信任關係的含義。** 回程封包由受信任的世界簽章，進步的數值是那個世界算出來的。原世界信任哪把金鑰，就接受那個世界說角色學到了什麼，只受自己設定檔的倍率與 `cap` 限制。不信任某個世界的進步，就不要把它的金鑰放進信任清單；只想收某些技能域的進步，就把其他技能域設成 `returns: false`。

---

## 已知限制

- **其他受信任世界可以搶先用掉快照（拒絕服務，不是竊取）。** 拿得到 home 區塊的不只角色去過的世界：封包檔是明文，持有封包檔的人都可以把它交給任何一個受信任的世界。若原世界信任那個世界的金鑰，那個世界可以把這個區塊放進自己簽的、目標為原世界的封包，先送回原世界。原世界會還原一次：快照是角色離開時的數值；加上「進步帶回」，那個世界也能聲稱角色進步了，但它本來就能為任何角色簽出任意的換算數值，這沒有增加它的能力，而且仍受原世界的倍率與 `cap` 限制。之後玩家真正回家時，快照已用過，只能走換算。協定層擋不住這件事，因為合法的回程本來就可能經過別的世界，簽回程封包的不一定是角色當初去的那一個。減輕方式：快照必須是最新一份、角色 id 與紀錄一致，才會被用；還原紀錄記下送來的世界、部署與金鑰（`origin_world`、`origin_deployment`、`origin_key_id`）以及快照的封存時間，而且永遠不清，營運者可以查出是誰，並把那把金鑰從信任清單移除。
- **home 區塊對途經世界是明文。** 原生技能與保管參照沒有加密，途經世界看得到（但不會套用）。需要保密的話，要另外做加密，這一版沒有。
- **只寫目標世界、不寫部署時，同一個世界的每個部署各自可以匯入一次。** 一個世界有多個部署、各自有紀錄時，匯出要用 `target.deployment_id` 指定部署，或讓那些部署共用同一個紀錄目錄。
- **快照只在封存它的那個部署還原。** 紀錄是每個部署各自的；回到同一個世界的另一個部署時，走換算。
- **時鐘大幅倒退，或先往前跳再跳回。** 過期超過 1 天的匯入紀錄會被清掉；若主機時鐘之後倒退超過 1 天，那個封包可能被當成未過期再匯入一次。時鐘先往前跳超過 31 天、在那段期間有匯入或原世界匯出（清理會寫回檔案），再跳回正確時間，也是同一種情況。
- **紀錄的大小上限。** 清理在讀進紀錄之後才做，讀取有 64 MiB 上限。31 天內的有效紀錄若真的超過上限（需要受信任的簽章者大量送件，或原世界角色極多），匯入與原世界匯出會停止並說明，要由營運者處理。每個角色最新的一筆 home 紀錄、還原與放棄紀錄都不清。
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
seed nexus export character.json --pack path/to/pack --key KEYDIR/<key_id>.key --ledger STATE_DIR \
    --target-world winged-realm [--target-deployment wr-main] [--expires-in 24] > packet.json
seed nexus verify packet.json --trust trust.yaml [--world winged-realm [--deployment wr-main]]
seed nexus import packet.json --pack path/to/target-pack --trust trust.yaml --ledger STATE_DIR [--deployment wr-main]
seed nexus status AVATAR_ID --ledger STATE_DIR       # 角色是否外出中
seed nexus release AVATAR_ID --ledger STATE_DIR      # 營運者放棄外出中角色的快照
```

- `keygen` 印出的信任清單項目由 YAML 序列化器寫出，再讀回檢查：`123`、`yes`、`2026-12-19` 這類 id 會加引號，讀回仍是同樣的文字。
- `export` 一定要給 `--target-world`，`--key` 與 `--unsigned` 二選一。`--expires-in` 以小時計，預設 168（7 天），最多 720（30 天）。角色的原世界就是這裡時，有簽章的匯出要給 `--ledger`（本部署的紀錄目錄，也就是 `import` 用的那個），快照才記得住、之後才能還原；角色在外出中時拒絕（`away`）。
- `verify` 沒給 `--world` 時不比對目標世界：報告的 `target_checked` 是 `false`，標準錯誤另印一行提醒。
- `import` 的 `--deployment` 是本部署的 id；封包指定了部署時必須給，而且要相符。`import` 先把角色與報告完整印出（先確認輸出寫得出這些字元），成功後才寫入紀錄：輸出失敗時不留紀錄，同一個封包排除問題後可以再匯入。若印出後寫紀錄失敗，訊息會說明「印出的角色沒有記錄，不要使用」，結束碼 3。

結束碼：0 完成；1 拒絕（封包被拒絕，或匯出時角色外出中）；2 請求本身有問題（參數、檔案、沒有 `cryptography`、`release` 一個不在外出中的角色）；3 系統錯誤（例如紀錄的鎖等不到、磁碟滿、檔案寫不進去、輸出關閉，或任何未預期的錯誤），只印一行說明，不印 traceback，排除後重試即可（例外情況訊息會說明要先做什麼）。每個子指令的 `--help` 都列出這四個結束碼。`export --unsigned` 與 `--allow-unsigned` 只給開發用。

函式介面（`theseed.nexus`）：

```python
world = read_world("path/to/pack")                                   # 世界包與它的轉換設定
packet = export_avatar(character, world, read_key("KEYDIR/k1.key"),  # 簽好的 v2 封包
                       target_world="winged-realm", ledger=FileLedger("STATE_DIR"))     # 來源部署自己的紀錄
# 在目標部署：
result = import_avatar(packet, target, read_trust("trust.yaml"), FileLedger("STATE_DIR"),  # 目標部署自己的紀錄
                       deployment_id="wr-main")
result.character, result.suspended, result.report
is_away(FileLedger("STATE_DIR"), "sylph_07")                         # 原世界：角色是否外出中
release_avatar(FileLedger("STATE_DIR"), "sylph_07")                  # 原世界：營運者放棄快照
```

`import_avatar(..., deliver=callback)`：`callback(result)` 在紀錄的交易內、寫紀錄之前呼叫，呼叫端在這裡交出角色（寫出、存檔）；它丟出例外時不寫紀錄，同一個封包之後可以再匯入。

`now` 參數（測試用）必須是帶時區的 `datetime`；不帶時區的會被拒絕，不會被當成本地時間。

---

## 存檔整合接點

存檔整合（RFC-0003 的玩家層）這次不做，介面已經對齊：

- `export_avatar` 吃「玩家層的角色資料 dict」：只讀 `avatar_id`、`display_name`、`titles`、`appearance`、`appearance_original`、`skills`、`suspended_skills`、`home`。其他鍵（貨幣、物品、任務進度……）完全不讀，也不會進封包。
- `import_avatar` 回傳同樣形狀的 dict，可以直接寫回目標世界的玩家層。
- 保管參照 `origin_vault_ref` 由呼叫端提供（預設 `<world_id>:<avatar_id>`），之後由存檔層決定它指向哪裡。
- **外出中**：Nexus 在紀錄裡標記並拒絕再次匯出；「外出中不能遊玩」由存檔層負責。存檔層在載入原世界角色前問 `is_away(ledger, avatar_id)`（或 `away_status` 取得細節），外出中就不讓它進入遊戲。角色回來還原成功、或營運者 `release` 後，`is_away` 變回 `false`。紀錄目前是獨立的私有目錄（`FileLedger`），接上存檔後可以放在世界存檔目錄底下。
- 回到原世界時，`result.report["returned"]` 列出每個技能的快照值、換算值、採用值，存檔層可以存成給玩家看的紀錄。
- Nexus 保證只有原世界紀錄裡最新的那份 `home` 快照能還原，而且最多一次。
