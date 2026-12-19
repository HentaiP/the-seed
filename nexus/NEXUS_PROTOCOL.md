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
5. **來回不失真。** 角色離開「原世界」（home）時，原世界把自己的原生技能做成快照並簽章，也記進自己的紀錄。其他世界只負責帶著走，不套用。回到原世界、簽章驗證通過，而且這份快照是原世界記錄的最新一份、還沒還原過時，用快照還原。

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
- `seed audit --strict`：世界包的 `conversion_profile` 找不到、id 不合格或檔案格式不對，稽核失敗（`## ✗ nexus conversion profile`）。

格式（`nexus_profile: 1`）：

```yaml
nexus_profile: 1
profile_id: standard_melee_v1      # 與檔名相同
display_name: 標準近戰（無魔法）
status: provisional                # stable | provisional | demo
legacy_v1: false                   # true：也是 v1 轉換器的目標
skills:
  cap: 1000                        # 換算後的上限
  default_ratio: 0.85              # map 沒列的技能域：同名保留、乘這個倍率；null 表示暫停
  map:
    one_handed_sword: {local: one_handed_sword, ratio: 0.85}   # 倍率 (0, 1]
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

另外允許兩個說明用欄位 `currency`、`notes`（轉換不讀）。其他欄位一律拒絕。

目前的設定檔：

| id | 用途 |
| :--- | :--- |
| `standard_melee_v1` | 標準近戰、無魔法；範例世界「霧堰」用 |
| `social_crafting_v1` | 社交與製作（暫定，見 `social_crafting_v1.md`） |
| `floating_tower_melee`、`winged_fantasy_realm`、`ballistic_frontier` | 示範世界（`status: demo`）；v1 轉換器的三個目標 |

SDK 套件內附一份 `seed/profiles/*.yaml` 的複本（`theseed/nexus/profiles/`），安裝後在 checkout 外也能用；測試確保兩份相同。

---

## 封包 `the-seed/nexus-avatar/v2`

每一層都 `additionalProperties: false`。

| 欄位 | 內容 |
| :--- | :--- |
| `schema` | `the-seed/nexus-avatar/v2` |
| `packet_id` | UUID4 |
| `exported_at`、`expires_at` | UTC 時間（`YYYY-MM-DDTHH:MM:SSZ`，只接受 ASCII 數字）；兩個都必填，`expires_at` 最多在 `exported_at` 之後 30 天 |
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

文字欄位（`display_name`、`titles`、`appearance_ref`、兩個 `origin_vault_ref`）不能有看不見的字元：控制字元（C0、DEL、C1）、行與段落分隔符（U+2028、U+2029）、格式字元（bidi 覆寫與隔離、零寬空白、BOM、軟連字號等 Unicode Cf 類），以及其他顯示為空白的字元（例如 U+3164）。例外是 ZWNJ、ZWJ 兩個連接符：emoji 組合與好幾種文字需要它們，整個 SDK 都這樣處理（`theseed.core.text.ALLOWED_FORMAT`）。只由空白組成的名稱也拒絕。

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

- 匯入紀錄（ledger）是每個部署私有目錄裡的 `nexus-imports.jsonl`，在排他鎖下讀取、建索引、追加。同一個目錄也記錄這個部署封存的 home 快照（見「來回規則」），所以匯出與匯入要給同一個目錄。被拒絕的封包不留紀錄。
- 紀錄會清掉不再影響判斷的條目：封包過期超過 1 天的匯入紀錄（那個封包在查紀錄之前就會以 `expired` 拒絕），以及被同一角色較新快照取代的封存紀錄。每個角色最新的一筆 home 紀錄一律保留。清理時在同一把鎖下以原子替換重寫檔案，所以紀錄不會一路長到 64 MiB 上限而讓之後的匯入全部停擺。v1 封包（開發模式）沒有效期，它的紀錄不清。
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
- 這個世界是角色的原世界時（角色身上沒有 `home`，或 `home.world_id` 就是這裡）：做新的 `home` 快照，內容是本地技能、暫停技能、保管參照，用本部署金鑰封存（`home.seal`），並在本部署的紀錄寫一筆 `home_sealed`（角色、快照 id、封存時間、部署與金鑰）。這筆紀錄寫好才交出封包。同一角色之後再匯出，會封一份新的快照，舊的從此作廢。
- 角色只是來訪時：原封不動帶著原本的 `home`。

**進入時（匯入）**

- 不是原世界：每個技能域依目標世界的設定換算。
  - 被暫停（設定檔的 `suspend`，或世界包 `ruleset.magic_system: none` 時的 magic 分類）→ 放進暫停技能，數值不變。
  - 有對應 → 換成本地技能，`數值 × 倍率` 四捨五入，不超過 `cap`。
  - 沒有對應、或不是已知的技能域 → 也放進暫停技能，不刪除。
  - `home` 原樣帶著，給下一次匯出用。
- 回到原世界：以下全部成立才用快照還原本地技能與暫停技能，否則照一般規則換算，報告寫明原因。
  1. `home.world_id` 等於目標世界，封包有有效簽章。
  2. `home.seal` 由信任清單中可代表該世界的金鑰簽出。
  3. 本部署紀錄裡，這個角色最新的一筆 home 紀錄就是這份快照的 `home_sealed`，而且封存時間、部署、金鑰都一致。
  - 還原時寫一筆紀錄，之後這份快照就算「已還原」，不再使用。
  - 比較舊的快照永遠不用：先匯出 S1、再匯出 S2，不論 S1、S2 的回程封包哪個先到，S1 都只走換算。所以重放舊封包不能把角色倒回舊的數值。
  - 本部署沒有紀錄的快照（別的部署封存的，或紀錄遺失）也不用。
- 報告的保管參照只有回到原世界時才列出 `home_vault_ref`；在別的世界，home 區塊只是帶著，不讀進報告。
- 外觀：超出目標範圍的數值夾到範圍內，原值記在角色的 `appearance_original` 與報告的 `appearance_clamped`。
- 報告列出：信任等級、換算明細、新暫停的技能域與原因、外觀夾值、保管參照（`origin_vault_ref`、`home_vault_ref`）、不轉移的項目。

---

## 已知限制

- **其他受信任世界可以搶先用掉快照（拒絕服務，不是竊取）。** 角色去過的世界看得到它的 home 區塊。若原世界也信任那個世界的金鑰，那個世界可以把這個區塊放進自己簽的、目標為原世界的封包，先送回原世界。原世界會還原一次：還原的是角色離開時的數值，不會多出任何東西；但之後玩家真正回家時，快照已用過，只能走換算。協定層擋不住這件事，因為合法的回程本來就可能經過別的世界，簽回程封包的不一定是角色當初去的那一個。減輕方式：快照必須是最新一份、角色 id 與紀錄一致，才會被用；還原紀錄記下送來的世界與部署（`origin_world`、`origin_deployment`），營運者可以查出是誰，並把那把金鑰從信任清單移除。
- **home 區塊對途經世界是明文。** 原生技能與保管參照沒有加密，途經世界看得到（但不會套用）。需要保密的話，要另外做加密，這一版沒有。
- **只寫目標世界、不寫部署時，同一個世界的每個部署各自可以匯入一次。** 一個世界有多個部署、各自有紀錄時，匯出要用 `target.deployment_id` 指定部署，或讓那些部署共用同一個紀錄目錄。
- **快照只在封存它的那個部署還原。** 紀錄是每個部署各自的；回到同一個世界的另一個部署時，走換算。
- **時鐘大幅倒退。** 過期超過 1 天的匯入紀錄會被清掉；若主機時鐘之後倒退超過 1 天，那個封包可能被當成未過期再匯入一次。
- **金鑰目錄的上層目錄不檢查。** `read_key` 檢查金鑰檔與它所在的目錄。上層目錄若別人可寫，別人可以把金鑰目錄換成本人的另一個目錄，但換不成他自己的（擁有者不是本人會被拒絕）。

---

## v1 相容

- v1 封包沒有簽章，`integrity_hash` 只是摘要，不能證明來源。
- 匯入 v1 封包視為未簽章的舊版：只在開發模式接受，報告標記 `legacy v1 (development mode)`；摘要仍會重算，不符就拒絕；同一個 v1 封包不能匯入兩次。
- v1 的技能名稱若不是標準技能域，以暫停狀態保存。
- 舊指令保留並標為舊版：`python scripts/nexus_convert.py --test | --demo`、`seed nexus --test | --demo | --convert AVATAR.json --target PROFILE`、MCP 的 `nexus_profiles`／`nexus_convert`。它們仍產出 v1 封包，三個目標世界改由 `legacy_v1: true` 的設定檔提供，輸出與過去逐位元組相同。

---

## 指令

```bash
seed nexus keygen --keys KEYDIR --deployment mw-main --world mistweir-example > trust-entry.yaml
seed nexus export character.json --pack path/to/pack --key KEYDIR/<key_id>.key --ledger STATE_DIR \
    --target-world winged-realm [--target-deployment wr-main] [--expires-in 24] > packet.json
seed nexus verify packet.json --trust trust.yaml [--world winged-realm [--deployment wr-main]]
seed nexus import packet.json --pack path/to/target-pack --trust trust.yaml --ledger STATE_DIR [--deployment wr-main]
```

- `export` 一定要給 `--target-world`。`--expires-in` 以小時計，預設 168（7 天），最多 720（30 天）。角色的原世界就是這裡時，要給 `--ledger`（本部署的紀錄目錄，也就是 `import` 用的那個），快照才記得住、之後才能還原。
- `import` 的 `--deployment` 是本部署的 id；封包指定了部署時必須給，而且要相符。

結束碼：0 完成；1 封包被拒絕；2 請求本身有問題（參數、檔案、沒有 `cryptography`）；3 系統錯誤（例如紀錄的鎖等不到、磁碟滿、檔案寫不進去），只印一行說明，不印 traceback，排除後重試即可。`export --unsigned` 與 `--allow-unsigned` 只給開發用。

函式介面（`theseed.nexus`）：

```python
world = read_world("path/to/pack")                                   # 世界包與它的轉換設定
packet = export_avatar(character, world, read_key("KEYDIR/k1.key"),  # 簽好的 v2 封包
                       target_world="winged-realm", ledger=FileLedger("STATE_DIR"))     # 來源部署自己的紀錄
# 在目標部署：
result = import_avatar(packet, target, read_trust("trust.yaml"), FileLedger("STATE_DIR"),  # 目標部署自己的紀錄
                       deployment_id="wr-main")
result.character, result.suspended, result.report
```

`now` 參數（測試用）必須是帶時區的 `datetime`；不帶時區的會被拒絕，不會被當成本地時間。

---

## 存檔整合接點

存檔整合（RFC-0003 的玩家層）這次不做，介面已經對齊：

- `export_avatar` 吃「玩家層的角色資料 dict」：只讀 `avatar_id`、`display_name`、`titles`、`appearance`、`appearance_original`、`skills`、`suspended_skills`、`home`。其他鍵（貨幣、物品、任務進度……）完全不讀，也不會進封包。
- `import_avatar` 回傳同樣形狀的 dict，可以直接寫回目標世界的玩家層。
- 保管參照 `origin_vault_ref` 由呼叫端提供（預設 `<world_id>:<avatar_id>`），之後由存檔層決定它指向哪裡。
- 匯出後原世界的角色要不要鎖定，由存檔層決定；Nexus 保證只有原世界紀錄裡最新的那份 `home` 快照能還原，而且最多一次。
