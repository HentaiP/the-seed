# RFC-0002：跨區存檔與共用旗標

- **狀態（Status）**：`Draft`
- **作者（Author）**：`@HentaiP`
- **建立日期（Date）**：`2026-12-18`
- **影響模組（Scope）**：`kernel/`（world-pack 選填欄位）、`sdk/python`（`theseed-session` 存檔、`theseed-pack` 檢查、`theseed-world` 旗標判定）
- **相關**：RFC-0003（多人共用世界：旗標的作用域 `scope`）

---

## 1. 提案動機（Motivation）

目前一份存檔只對應一個區域（zone）：

- `the-seed/save/v1` 的 `world.json` 存的是單一區域的世界快照，`pack` 鎖只記載入這個區域時讀到的檔案。
- 旗標只在區域內有效。`flag_rules` 的 `requires_flags`、`excludes_flags`，以及 NPC 的 `appears_when`，只能指向本區宣告的旗標，`seed audit --strict` 也這樣檢查。
- 換區域等於換一份存檔，前一個區域成立的旗標，下一個區域讀不到。

多區域的世界已經需要跨區進度。例如 World #001 的長線劇情：甲區交給玩家的信物、在乙區才用得到；甲區接下的委託，要在乙區取件。這些都是**玩家個人的跨區劇情進度**，需要「乙區讀得到甲區成立的旗標」，而且「乙區不能改寫甲區的旗標」。

這份 RFC 只補這一層：**一份存檔涵蓋整個世界包的多個區域，加上可以跨區讀取的共用旗標。** 背包、物品、角色數值不在範圍內，另開 RFC。多人模式下旗標屬於誰（作用域），由 RFC-0003 定義；本 RFC 的「跨區可讀」與它是兩個獨立的維度（§2.2）。

## 2. 具體設計方案（Detailed Design）

### 2.1 共用旗標的宣告（world-pack 選填欄位）

在 `world-pack.yaml` 新增選填的 `shared_flags`，列出哪些旗標可以跨區讀取，以及由哪一區負責寫入：

```yaml
shared_flags:
  heirloom_flute_received:
    owner: "zone-094"        # 只有這一區可以讓它成立
  courier_job_accepted:
    owner: "zone-021"
```

- 鍵是旗標名稱，**共用旗標的名稱在整個世界包內唯一**：`shared_flags` 是一個對照表，同一個名稱只能有一個 `owner`；`owner` 以外的區域也不得宣告同名的旗標（`seed audit --strict` 擋下，見 §2.5）。因此 `<zone_id>/<flag>` 的寫法在引用端仍然明確，而鍵本身不必重複寫區域。
- 共用旗標仍然要在 `owner` 區的任務裡宣告（`flag_rules` 或任務本文），成立條件照舊由該區判定。
- **寫入只限 `owner` 區**：其他區域的引擎不會讓它成立。
- **讀取不限區域**：任何區域的 `flag_rules` 與 NPC `appears_when` 都可以引用（§2.3）。
- 旗標一旦成立就不會被撤回（§2.7）。

### 2.2 跨區可讀與作用域是兩個維度

| 維度 | 欄位 | 決定什麼 |
| :--- | :--- | :--- |
| 跨區可讀 | `world-pack.yaml` 的 `shared_flags` | 別的區域能不能以 `<zone_id>/<flag>` 讀到它 |
| 作用域 | `owner` 區 `flag_rules.<flag>.scope`（RFC-0003 §2.1），`player`（預設）或 `world` | 多人模式下，它屬於成立它的那位玩家，還是所有玩家共用 |

- 兩者互不推導：共用旗標**預設是 `player`**。本 RFC 動機裡的信物、委託都是 `scope: player` 的共用旗標——在多人世界裡，A 在甲區拿到信物，只有 A 在乙區看得到；B 要自己拿。只有作者明寫 `scope: world` 的共用旗標（例如「港口的大門已經修好」）才是全服共用。
- 單人遊玩只有一位玩家，`scope` 不影響任何判定；本 RFC 的單人行為與 `scope` 無關。

### 2.3 跨區引用的寫法

在 `requires_flags`、`excludes_flags`，以及 NPC `appears_when` 的 `requires_flags` 裡，以 `<zone_id>/<flag>` 引用別區的共用旗標，本區旗標照舊只寫名稱：

```yaml
flag_rules:
  flute_returned_home:
    requires_flags: ["zone-094/heirloom_flute_received"]
    trigger: "玩家把家傳笛子交還給老樂師"
```

```yaml
# npcs/npc-old-musician.md 的 frontmatter
appears_when:
  requires_flags: ["zone-094/heirloom_flute_received"]
```

- 判定時，本區旗標查本區快照，`<zone_id>/<flag>` 查存檔的共用旗標清單（多人模式下依該旗標的作用域，查世界層或本回合玩家的玩家層，見 RFC-0003 §2.1）。
- 引用自己所在區域的共用旗標時寫名稱，不寫 `<zone_id>/`（寫了是錯誤）。

### 2.4 跨區互斥：對稱

`excludes_flags` 在區內是對稱互斥（`World.exclusive`），跨區也一樣：

```yaml
# zone-b 的任務
flag_rules:
  flag_b:
    excludes_flags: ["zone-a/relic_found"]
```

- 這條宣告成立一組互斥對 `{zone-b 的 flag_b, zone-a/relic_found}`。**不論哪一端先成立，後成立的一端都被拒絕**：先在 `zone-b` 成立 `flag_b`，之後在 `zone-a` 嘗試成立 `relic_found` 時，`zone-a` 的引擎同樣拒絕。
- 做法：載入世界包時建立全包的互斥索引；`owner` 區判定共用旗標時，也查索引裡另一端所在區域已成立的旗標（單人：存檔裡那一區的快照；多人：見 RFC-0003 §2.5）。這只用於拒絕，**不讓 `owner` 區的 `flag_rules` 讀到另一區的私有旗標**；`flag_b` 沒有列在 `shared_flags`，就仍然只有 `zone-b` 讀得到。
- 互斥對的兩端必須是同一個作用域（都是 `player`，或都是 `world`）；跨作用域的互斥由 `seed audit --strict` 擋下（RFC-0003 §2.5）。

### 2.5 `seed audit --strict` 的全包檢查

現有的檢查只看單一區域。新增下列以整個世界包為範圍的檢查，任何一項不過都是錯誤：

- **區域識別碼**：宣告了 `zone_id` 的區域，`zone_id` 在全包內唯一；使用 `shared_flags` 或任何 `<zone_id>/<flag>` 引用的世界包，每個區域都必須宣告 `zone_id`。
- **引用**：`<zone_id>/<flag>` 的 `zone_id` 必須是世界包裡存在的區域；這個旗標必須列在 `shared_flags`，而且 `owner` 就是該區域；`owner` 區必須真的宣告了這個旗標。不允許引用別區沒有列為共用的旗標（區內旗標維持私有）。`appears_when` 的引用適用同樣的規則。
- **名稱**：`owner` 以外的區域不得宣告與共用旗標同名的旗標；`shared_flags.<flag>.owner` 必須是存在的區域。
- **全包循環相依**：把每一區 `flag_rules` 的 `requires_flags`（含跨區引用）連成一張全包的相依圖；圖中有環（例如 `zone-a/x` 需要 `zone-b/y`，`zone-b/y` 又需要 `zone-a/x`）是錯誤，訊息列出整個環。
- **互斥的作用域**：互斥對的兩端作用域不同是錯誤（§2.4）。
- 依賴互斥對兩端的旗標或 NPC（永遠無法成立或登場），維持現有規則，跨區時同樣列出；它是警告，不讓 `--strict` 失敗。

### 2.6 存檔格式 `the-seed/save/v2`：索引加每區一檔

```
<save>/
  index.json          # the-seed/save/v2：提交點
  zones/<file>.json   # the-seed/zone-save/v1：一個區域的快照
  memory/             # NPC 記憶（§2.8）
  world.v1.json       # 從 v1 遷移時保留的原檔（只在遷移過的存檔裡）
```

`index.json`：

```json
{
  "schema": "the-seed/save/v2",
  "pack": {"files": {"world-pack.yaml": "sha256:…"}},
  "current_zone": "zone-021",
  "shared_flags": ["zone-094/heirloom_flute_received"],
  "zones": {
    "zone-021": {"file": "zones/3f9a….json", "sha256": "sha256:…", "turn": 12},
    "zone-094": {"file": "zones/c01e….json", "sha256": "sha256:…", "turn": 40}
  }
}
```

區域檔（`the-seed/zone-save/v1`）：

```json
{"schema": "the-seed/zone-save/v1", "zone_id": "zone-021",
 "pack": {"files": {"…": "sha256:…"}}, "world": {"…": "…"}, "turn": 12, "consolidated_day": 3}
```

- **區域檔**的內容就是 v1 存檔的 `pack`、`world`、`turn`、`consolidated_day`，各區各自保存。區域的 `pack` 也記下它存檔時讀到的 `world-pack.yaml`。
- **`index.json` 是唯一的提交點。** 每次寫入：先把有變動的區域寫成**新檔名**的區域檔（不覆蓋索引正在指向的檔），寫完後以原子替換寫入新的 `index.json`，最後刪除索引不再指向的區域檔。中途失敗時，舊索引與它指向的檔都還在，存檔停在上一次提交。讀取時只讀索引指向的檔，並比對 `sha256`；不符就拒絕恢復。索引沒有指向的檔一律忽略，下次寫入時清掉。
- 一般回合只寫目前區域的區域檔與索引兩個檔，與區域數量無關。
- **`shared_flags`** 是已成立的共用旗標，一律寫成 `<zone_id>/<flag>`，只放在索引裡。`owner` 區成立共用旗標時，該區的區域檔與索引的清單在同一次提交裡生效（索引替換的那一刻）。索引的清單裡每一項，都必須在 `owner` 區的快照裡成立，否則拒絕恢復。
- 最上層的 `pack` 只鎖 `world-pack.yaml`。某一區的檔案改了，只影響那一區的恢復，不連帶讓其他區域無法讀取。
- `current_zone` 記錄上次所在的區域，`seed play --save DIR` 不指定區域時就從這裡繼續。
- `zones.<zone_id>.turn` 與區域檔的 `turn` 相同；所有區域的 `turn` 加總是這份存檔的**提交回合數**（NPC 記憶的提交點，§2.8）。
- **大小上限**：`index.json` 與每個區域檔各自讀回的上限預設 1 MiB，可由呼叫端設定（`max_bytes`）。索引每區約一百多位元組，數千個區域仍在上限內；單一區域的快照有固定上限（例如 `last_reply` 最多 600 字元），不會隨區域數量變大。
- 寫入仍只經過 `theseed.fs.SaveRoot`：原子替換、拒絕連結與特殊檔。區域檔的檔名由引擎產生（隨機十六進位），不從 `zone_id` 推導，所以 `zone_id` 的字元不影響檔名。
- 匯入 RFC-0003 的共用世界時，各區快照的 `minute` 怎麼收斂成單一世界時鐘，見 RFC-0003 §2.8。

**世界包變更與 `--accept-pack-change`。** 恢復某一區時，比對該區的鎖（含它存檔時的 `world-pack.yaml`）；沒有快照的區域比對最上層的鎖。有變更就逐檔列出（`changed:`／`added:`／`removed:`），需要 `--accept-pack-change` 才恢復。接受變更時：

- 該區不再宣告的旗標從該區快照移除，逐一列出。
- 共用旗標清單裡，世界包已經不再共用的項目（`shared_flags` 移除了它，或改了 `owner`，舊的 `<舊 owner>/<flag>` 就不再成立）從清單移除，逐一列出。清單只會變小，不會因此新增項目。
- `owner` 改到另一區時，已成立的狀態**不轉移**：新的 `owner` 區從未成立開始，玩家要在新的 `owner` 區重新達成；舊 `owner` 區快照裡的同名旗標，在該區不再宣告它時（§2.5 不允許非 `owner` 宣告）依上一條移除。
- 下一次寫入記錄新的鎖。

### 2.7 執行時的規則

- 換區時，引擎載入目標區的快照（沒有就從頭開始），共用旗標清單整份帶過去，供 `flag_rules` 與 `appears_when` 判定。
- 旗標仍然只由引擎依 `flag_rules` 判定成立，模型不能直接寫入。這條和現在相同。
- **不支援撤回。** 引擎的旗標是單調的：一旦成立就一直成立，世界包沒有撤回的語法，回合也不會撤回旗標。要表達「情況改變了」，作者宣告一個與它互斥的新旗標（例如 `bridge_repaired` 之後的 `bridge_collapsed_again`，兩者 `excludes_flags`），讓依賴的條件改看新旗標。之後若需要撤回，另開 RFC 定義語法與它對記憶、公告的影響。

### 2.8 NPC 記憶

本 RFC 不改 NPC 記憶的內容與召回，只明定它在 v2 存檔裡的位置與提交點：

- **路徑**：`VENDOR` 層級的 NPC 記憶屬於區域，放在 `memory/zones/<zone_id>/<npc_id>/`；其他會記憶的層級（`COMPANION`、`WORLD_UNIQUE`）屬於 NPC 本身，放在 `memory/<npc_id>/`，同一個 NPC 出現在兩個區域時共用一份記憶。區域重設只清 `memory/zones/<zone_id>/`。
- **提交點**：每筆記憶事件記下它所在回合的**存檔提交回合數**（所有區域 `turn` 的加總，§2.6），不是單一區域的 `turn`。恢復存檔、存檔寫入失敗、或放回較舊的存檔時，丟棄 `turn` 大於 `index.json` 提交回合數的事件。因為計數是全存檔共用的，進入回合數較少的區域，不會誤刪其他區域已提交的記憶。
- **v1 → v2 遷移**：記憶目錄不必搬動。v1 的記憶路徑已經是上面的配置；v1 只有一個區域，它的 `turn` 就等於遷移後 v2 的提交回合數，所以既有事件的 `turn` 不變。

## 3. 相容性與遷移影響（Compatibility & Migration）

- **world-pack**：`shared_flags` 是選填欄位，不寫就和現在完全一樣，`the-seed/world-pack/v1` 不升版。
- **新 SDK 讀舊世界包**：完全相容。
- **舊 SDK 讀新世界包**：不相容。現行 `MANIFEST_SPEC` 嚴格拒絕未知鍵，含 `shared_flags` 的 `world-pack.yaml` 會被舊版 SDK 拒絕；含 `<zone_id>/<flag>` 的 `requires_flags`、`excludes_flags`、`appears_when` 也不是舊版接受的旗標名稱。使用本 RFC 欄位的世界包，需要支援本 RFC 的 SDK 版本。
- **存檔**：SDK 同時讀得懂 v1 與 v2。讀到 v1（`world.json`）時，在記憶體裡包成只有一個區域的 v2（`zones.<zone_id>` 放原內容、`shared_flags` 為空）；第一次寫回時才存成 v2（`index.json` 加區域檔），原檔改名保留為 `world.v1.json`。舊版 SDK 讀不懂 v2。
- **單區世界**：不使用 `shared_flags` 的世界包，存成 v2 後行為與 v1 相同。
- **`nexus-avatar/v1`**：不受影響。共用旗標屬於世界內的進度，不隨角色轉移。

## 4. 替代方案與風險評估（Alternatives & Risks）

| 做法 | 不採用的原因 |
|---|---|
| 所有旗標全域共用、扁平命名 | 區域之間容易撞名；任何區域都能改別區的旗標，作者無法掌握自己的劇情。 |
| 每區一份獨立存檔，換區時把旗標複製過去 | 兩份存檔各自演進，容易不一致，回溯或讀舊檔時難以判斷哪份正確。本 RFC 的每區一檔由同一個索引提交，不是獨立存檔。 |
| 單一 `world.json` 放所有區域 | 實作最簡單，但大小隨區域數量成長，百區規模容易超過讀回上限；每次寫入都要重寫所有區域。 |
| 共用旗標以 `<zone_id>/<flag>` 為鍵 | 可行，但同一個名稱在不同區域代表不同旗標，作者與玩家都容易混淆；改為要求共用旗標名稱全包唯一。 |
| 共用旗標一律是全服共用（`world`） | 個人跨區任務無法成立：一人拿到信物，全服都算拿到。改為兩個維度（§2.2）。 |
| 開放任意共用狀態（數值、物品、文字） | 範圍太大；物品與數值各有自己的規則，應該分別設計。 |
| 多個區域都能寫同一個共用旗標 | 劇情狀態難以掌握，也難以判定互斥；維持單一 `owner`。 |

風險：

- **跨區互斥要讀另一區的狀態**：引擎為了拒絕互斥的另一端，需要讀另一區已成立的旗標（§2.4）。這只在判定互斥時發生，不經過 `flag_rules`，作者看不到私有旗標。
- **沒有撤回**：寫錯的旗標無法在遊戲內收回，只能靠互斥的新旗標表達改變（§2.7）。
- **跨區引用的區域改名或刪除**：由 `seed audit --strict` 擋下，不在執行時才發現。
- **存檔檔案變多**：每區一檔。只寫有變動的區域，讀取只讀需要的區域。

## 5. 驗收標準（Acceptance Criteria）

以兩個區域的範例世界包驗證：`zone-a` 宣告共用旗標 `relic_found`（`owner: zone-a`），`zone-b` 的任務 `requires_flags: ["zone-a/relic_found"]`。

| 測試 | 預期結果 |
|---|---|
| 在 `zone-a` 成立 `relic_found` 後換到 `zone-b` | `zone-b` 的任務條件成立 |
| 未成立 `relic_found` 就進 `zone-b` | 任務條件不成立，引擎拒絕成立依賴它的旗標 |
| `zone-b` 的 NPC `appears_when` 需要 `zone-a/relic_found` | 成立前不登場，成立後可登場 |
| `zone-b` 嘗試成立 `zone-a/relic_found` | 引擎拒絕，回報「只有 owner 區可以寫入」 |
| `zone-b` 的 `flag_b` 宣告 `excludes_flags: ["zone-a/relic_found"]`，先成立 `flag_b` 再到 `zone-a` 成立 `relic_found` | `zone-a` 拒絕 `relic_found`；反過來的順序，`zone-b` 拒絕 `flag_b` |
| `zone-b` 引用 `zone-a` 沒有列在 `shared_flags` 的旗標（含 `appears_when`） | `seed audit --strict` 失敗並指出旗標名稱 |
| 引用不存在的區域 `zone-x/relic_found` | `seed audit --strict` 失敗並指出區域 |
| 兩個區域宣告同一個 `zone_id` | `seed audit --strict` 失敗並指出 `zone_id` |
| `zone-a/x` 需要 `zone-b/y`，`zone-b/y` 需要 `zone-a/x` | `seed audit --strict` 失敗並列出環 |
| `zone-b` 宣告與共用旗標 `relic_found` 同名的旗標 | `seed audit --strict` 失敗 |
| 只修改 `zone-b` 的檔案後恢復存檔 | `zone-a` 正常恢復；`zone-b` 列出變更，需 `--accept-pack-change` |
| `world-pack.yaml` 移除 `relic_found` 的共用宣告後，以 `--accept-pack-change` 恢復 | 清單移除 `zone-a/relic_found` 並列出；`zone-b` 依賴它的條件不成立 |
| 讀取既有的 v1 存檔 | 正常恢復，第一次寫回後變成 `index.json` 加區域檔，`world.v1.json` 保留；記憶不搬動、不遺失 |
| 寫入中途失敗（區域檔已寫、索引未替換） | 存檔停在上一次提交；共用旗標清單與區域快照一致；比存檔新的記憶被丟棄 |
| 區域檔內容與索引的 `sha256` 不符 | 拒絕恢復並指出區域 |
| 100 個區域都有快照 | 每次回合只寫兩個檔；索引與各區域檔都在讀回上限內 |
| 在 `zone-a`（10 回合）與 `zone-b`（3 回合）都有記憶後進入 `zone-b` | `zone-a` 的記憶不被丟棄 |

- [ ] 已附上可驗證的測試案例或範例檔（實作時在 SDK 補上兩區範例世界包與上列測試）
- [ ] 已於社群公開討論滿 72 小時並凝聚共識
