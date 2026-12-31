# `templates/` — 世界包範本

`scripts/validate_world.py` 會檢查這裡的 **10 個核心範本**是否齊全，並對整個 `kernel/`、`nexus/`、`systems/`、`engine/`、`templates/`、`rfcs/` 做商標掃描。範本本身可以直接組成一個合格的區域——`kernel/runtime/test_seed_runtime.py` 會用這裡的檔案跑一次驗證。

| 核心範本 | 用途 |
| :--- | :--- |
| `world-pack.yaml` | 世界包 manifest（`ruleset.magic_system` 必填） |
| `zone-README.md` | 區域說明與「空間／地標」段 |
| `environment.yaml` | 感官總線（sensory bus）；選填的 `cycles`（自訂時段）以註解示範 |
| `npc-persona.md` | NPC 卡（引擎讀的：`knows`／`does_not_know`、作息、邊界）；選填的 `aliases`、`appears_when` 以註解示範，`publicly_known` 以註解說明 |
| `quest.md` | 任務範本；選填的 `flag_rules`（旗標的成立條件）以註解示範 |
| `boss.md` / `skill.yaml` / `item.md` / `guild.md` / `audio.md` | 首領、技能、物品、公會、音訊 |

## 選填欄位

`cycles`、`aliases`、`appears_when`、`flag_rules` 是執行層的選填欄位，現在都在範本裡：以註解示範，不取消註解就和以前一樣（向下相容），取消註解的範例同樣是合格的寫法。

它們依照外部世界包 World #001 的 RFC-0002 中已被接受的提案加入；格式、驗證規則與完整範例見 [`kernel/runtime/README.md`](../kernel/runtime/README.md)。

## `persona.md` — 敘事層的搭檔

`persona.md` 不算在上面的 10 個核心範本裡，但它是 `npc-persona.md` 的**敘事層搭檔**：

- `npc-persona.md` 產出 **NPC 卡**（`<zone>/npcs/*.md`）：引擎讀的檔案，決定誰能登場；知道什麼、不能越過哪條線，則是敘事者照提示詞遵守的邊界（模型執行，由 `boundary_probe` 抽樣檢查，引擎不讀台詞）。衝突時具有最終效力。
- `persona.md` 產出 **人格檔案**（`<zone>/personas/*.md`，選填）：敘事者讀的檔案，寫這個人怎麼想、怎麼說話、什麼會讓他動搖，外加一張給驗收用的「測試錨點」表。

兩者以 `npc_id` 對應（每個 NPC 最多一份基礎人格，每個時期另可有一份同層級的人格，未指定時沿用基礎人格）。**衝突時一律以 NPC 卡為準**，人格檔案：

- 不能讓角色知道 `does_not_know` 的事。
- 不能讓他在 `appears_when` 成立前登場。
- 也不能讓任何旗標成立。

格式、驗證規則與知識邊界試探（`kernel/runtime/boundary_probe.py`）見 [`kernel/runtime/README.md`](../kernel/runtime/README.md)。
