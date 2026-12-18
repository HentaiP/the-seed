# RFC-0002：跨區存檔與共用旗標

- **狀態（Status）**：`Draft`
- **作者（Author）**：`@HentaiP`
- **建立日期（Date）**：`2026-12-18`
- **影響模組（Scope）**：`kernel/`（world-pack 選填欄位）、`sdk/python`（`theseed-session` 存檔、`theseed-pack` 檢查）

---

## 1. 提案動機（Motivation）

目前一份存檔只對應一個區域（zone）：

- `the-seed/save/v1` 的 `world.json` 存的是單一區域的世界快照，`pack` 鎖只記載入這個區域時讀到的檔案。
- 旗標只在區域內有效。`flag_rules` 的 `requires_flags`、`excludes_flags` 只能指向本區宣告的旗標，`seed audit --strict` 也這樣檢查。
- 換區域等於換一份存檔，前一個區域成立的旗標，下一個區域讀不到。

多區域的世界已經需要跨區進度。例如 World #001 的長線劇情：甲區交給玩家的信物、在乙區才用得到；甲區接下的委託，要在乙區取件。這些都需要「乙區讀得到甲區成立的旗標」，而且「乙區不能改寫甲區的旗標」。

這份 RFC 只補這一層：**一份存檔涵蓋整個世界包的多個區域，加上可以跨區讀取的共用旗標。** 背包、物品、角色數值不在範圍內，另開 RFC。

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

- 共用旗標仍然要在 `owner` 區的任務裡宣告（`flag_rules` 或任務本文），成立條件照舊由該區判定。
- **寫入只限 `owner` 區**：其他區域的引擎不會讓它成立，也不會清除它。
- **讀取不限區域**：任何區域的 `flag_rules` 都可以引用。

### 2.2 跨區引用的寫法

在 `requires_flags`、`excludes_flags` 裡，以 `<zone_id>/<flag>` 引用別區的共用旗標，本區旗標照舊只寫名稱：

```yaml
flag_rules:
  flute_returned_home:
    requires_flags: ["zone-094/heirloom_flute_received"]
    trigger: "玩家把家傳笛子交還給老樂師"
```

`seed audit --strict` 新增檢查：

- `<zone_id>/<flag>` 的 `zone_id` 必須是世界包裡存在的區域。
- 這個旗標必須列在 `shared_flags`，而且 `owner` 就是該區域。
- `owner` 區必須真的宣告了這個旗標。
- 不允許引用別區沒有列為共用的旗標（區內旗標維持私有）。

### 2.3 存檔格式 `the-seed/save/v2`

```json
{
  "schema": "the-seed/save/v2",
  "pack": {"files": {"world-pack.yaml": "sha256:…"}},
  "current_zone": "zone-021",
  "shared_flags": ["zone-094/heirloom_flute_received"],
  "zones": {
    "zone-021": {"pack": {"files": {"…": "sha256:…"}}, "world": {"…": "…"}, "turn": 12, "consolidated_day": 3},
    "zone-094": {"pack": {"files": {"…": "sha256:…"}}, "world": {"…": "…"}, "turn": 40, "consolidated_day": 9}
  }
}
```

- `zones.<zone_id>` 的內容就是 v1 存檔的 `pack`、`world`、`turn`、`consolidated_day`，各區各自保存。
- 最上層的 `pack` 只鎖 `world-pack.yaml`。某一區的檔案改了，只影響那一區的恢復，不連帶讓其他區域無法讀取。`--accept-pack-change` 照舊逐檔列出變更，只作用在變更的那一區。
- `shared_flags` 是已成立的共用旗標，一律寫成 `<zone_id>/<flag>`。`owner` 區成立旗標時，引擎同時寫進本區快照和這份清單，兩者在同一次原子寫入裡完成。
- `current_zone` 記錄上次所在的區域，`seed play --save DIR` 不指定區域時就從這裡繼續。
- 寫入仍只經過 `theseed.fs.SaveRoot` 的原子替換；`MAX_SAVE_BYTES` 從 1 MiB 改為可設定，預設值另議（見 §4）。

### 2.4 執行時的規則

- 換區時，引擎載入目標區的快照（沒有就從頭開始），共用旗標清單整份帶過去，供 `flag_rules` 判定。
- 判定 `requires_flags` 時，本區旗標查本區快照，`<zone_id>/<flag>` 查 `shared_flags`。
- 旗標仍然只由引擎依 `flag_rules` 判定成立，模型不能直接寫入。這條和現在相同。
- NPC 記憶維持現狀，按區域分開存放，不在本 RFC 範圍內。

## 3. 相容性與遷移影響（Compatibility & Migration）

- **world-pack**：`shared_flags` 是選填欄位，不寫就和現在完全一樣，`the-seed/world-pack/v1` 不升版。
- **存檔**：SDK 同時讀得懂 v1 與 v2。讀到 v1 時，在記憶體裡包成只有一個區域的 v2（`zones.<zone_id>` 放原內容、`shared_flags` 為空）；第一次寫回時才存成 v2，並保留一份 v1 備份。
- **單區世界**：不使用 `shared_flags` 的世界包，存成 v2 後行為與 v1 相同。
- **`nexus-avatar/v1`**：不受影響。共用旗標屬於世界內的進度，不隨角色轉移。

## 4. 替代方案與風險評估（Alternatives & Risks）

| 做法 | 不採用的原因 |
|---|---|
| 所有旗標全域共用、扁平命名 | 區域之間容易撞名；任何區域都能改別區的旗標，作者無法掌握自己的劇情。 |
| 每區一份存檔，換區時把旗標複製過去 | 兩份存檔各自演進，容易不一致，回溯或讀舊檔時難以判斷哪份正確。 |
| 開放任意共用狀態（數值、物品、文字） | 範圍太大；物品與數值各有自己的規則，應該分別設計。 |

風險：

- **存檔變大**：區域多的世界，單一 `world.json` 可能超過現在的 1 MiB 上限。需要討論預設上限，或改成每區一個檔案、最上層只放索引。
- **刪除旗標的語意**：目前 `excludes_flags` 只有互斥，沒有「撤銷」。共用旗標一旦成立是否可以撤回，本 RFC 先定為「只能由 `owner` 區撤回」，細節留待討論。
- **跨區引用的區域改名或刪除**：由 `seed audit --strict` 擋下，不在執行時才發現。

## 5. 驗收標準（Acceptance Criteria）

以兩個區域的範例世界包驗證：`zone-a` 宣告共用旗標 `relic_found`（`owner: zone-a`），`zone-b` 的任務 `requires_flags: ["zone-a/relic_found"]`。

| 測試 | 預期結果 |
|---|---|
| 在 `zone-a` 成立 `relic_found` 後換到 `zone-b` | `zone-b` 的任務條件成立 |
| 未成立 `relic_found` 就進 `zone-b` | 任務條件不成立，引擎拒絕成立依賴它的旗標 |
| `zone-b` 嘗試成立 `zone-a/relic_found` | 引擎拒絕，回報「只有 owner 區可以寫入」 |
| `zone-b` 引用 `zone-a` 沒有列在 `shared_flags` 的旗標 | `seed audit --strict` 失敗並指出旗標名稱 |
| 引用不存在的區域 `zone-x/relic_found` | `seed audit --strict` 失敗並指出區域 |
| 只修改 `zone-b` 的檔案後恢復存檔 | `zone-a` 正常恢復；`zone-b` 列出變更，需 `--accept-pack-change` |
| 讀取既有的 v1 存檔 | 正常恢復，第一次寫回後變成 v2，v1 備份保留 |
| 寫入中途失敗 | 原存檔不變，共用旗標清單與區域快照一致 |

- [ ] 已附上可驗證的測試案例或範例檔（實作時在 SDK 補上兩區範例世界包與上列測試）
- [ ] 已於社群公開討論滿 72 小時並凝聚共識
