---
quest_id: "q-001-belltower-echo"
title: "鐘樓的失落共鳴"
type: "side_story" # main_story | side_story | dynamic_ecology | hidden_chain
zone_id: "zone-001"
recommended_level: 5
repeatable: false
# 選填：until_flags（寫法和下面的 requires_flags 相同）：列出的旗標有任何一個成立，這個任務就結束，不再送給模型，它的旗標也不能再成立。
# 選填：during（本區的事件 id，或「事件 id/階段 id」）：這個任務只在那件事進行時出現，例如 during: ["still-water/alarm"]。
# 選填：afterwards（自己的旗標 → 一句話）：那個旗標成立的下一回合，玩家若還在場會看到什麼。不寫獎勵，也不寫下一步，例如
# afterwards: {zone001_bell_restored: "老人把手貼在鐘上，等它完全不抖了才放開。"}
# 選填：flag_rules（旗標的成立條件）。不寫就沒有條件：旗標只要規劃者判定玩家的行動夠格，隨時都能成立；
#   但任務還在等前置旗標、或標題寫到還沒登場的 NPC 時，沒有 trigger 的旗標不能成立（有 trigger 的可以），所以建議每個旗標都寫 trigger。
# 規則裡還可以寫 requires_any_flags：列出的旗標（至少兩個）有一個已成立就行，例如兩個結局之後都有的事；和 requires_flags 一起寫時兩邊都要滿足。
# 要加條件時，取消下面整段的註解。鍵是旗標名稱（下方「世界編年史旗標」那一行宣告的，或在這裡直接宣告新的）。
# 每條規則必須是 mapping，只接受下面這些鍵，而且都選填；完全沒有條件就寫成 {}（例如 zone001_bell_restored: {}），不能留空。
# flag_rules:
#   zone001_bell_restored:
#     requires_flags: []   # 這些旗標都已成立才行（本區已宣告的旗標名稱，不能是它自己）
#     excludes_flags: []   # 這些旗標只要有一個已成立就不行（兩兩互斥；只對列出的這一對生效）
#     phases: ["evening"]  # 只在這些時段成立（本區的時段 id；空 = 任何時段）
#     npc_present: []      # 這些 NPC 必須真的出現在本回合（本區的 npc_id）
#     trigger: "玩家把調音水晶裝回鐘樓，黃昏的鐘聲重新響起"  # 給規劃者讀的自然語言條件；引擎不解讀
---

# 委託：鐘樓的失落共鳴

## 1. 觸發條件與發佈者

- **發佈 NPC**：老鐘錶匠馬可（Tier 3 `QUEST_GIVER`）
- **觸發時機**：玩家抵達起始廣場並於黃昏時段與鐘樓互動。

## 2. 故事核心與情感衝突

說明這個任務不只是「打 10 隻怪」，而是如何揭示本區歷史、人物秘密或世界觀暗線。

## 3. 任務階段（Multi-Stage Progression）

1. **調查線索**：在廢棄水車坊尋獲斷裂的青銅音叉（無標記提示，需觀察環境線索）。
2. **抉擇分歧（Player Choice）**：
   - **路線 A（修復共鳴）**：深入遺跡核心找回調音水晶，觸發精英守衛戰。
   - **路線 B（揭露真相）**：將破損銘文交給情報販鑑定，解鎖隱藏後續支線。
3. **結局回饋**：區域環境產生可見變化（例如黃昏鐘聲重新響起，廣場 NPC 對話更新）。

## 4. 報酬與世界狀態影響

- **經驗與貨幣**：依 `systems/progression-curve.yaml` 對應層級結算
- **專屬道具**：`青銅共鳴護符`（`UNCOMMON`）
- **世界編年史旗標**：`world_flag.zone001_bell_restored = true`
