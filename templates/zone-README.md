---
zone_id: "zone-001"
name: "翡翠邊境與起始廣場"
en_name: "Emerald Frontier & Genesis Plaza"
tier: 1
recommended_level: [1, 10]
climate: "temperate_sunlit"
safe_zone_radius_m: 120
anti_crystal_boss_room: true
status: "draft"
maintainers:
  - "@your-github-handle"
---

# Zone 001：翡翠邊境與起始廣場

> **一句話世界觀定位**：用一句充滿畫面感的句子，讓玩家與 3D 美術一眼看懂本區靈魂。

## 1. 空間結構與關鍵地標（Spatial Layout）

<!-- 這一節每個粗體名稱是一個地點（至少兩個字）。它的文字在玩家還不知道那裡時就可能送給模型，不看旗標：不要寫未解鎖的內容，也不要寫到有登場條件的 NPC。粗體名稱寫上「隱藏」的項目、註解與程式碼區塊不會送出。 -->

- **主城安全區（Safe Zone）**：傳送門廣場、工匠工坊、冒險者酒館、公告石碑。
- **野外探索帶（Frontier Field）**：草原、遺跡、採集礦脈與動態天氣走廊。
- **迷宮塔與首領廳（Labyrinth & Boss Room）**：空間尺度、光影基調、機關陷阱與反轉移封印區。

## 2. 視覺、光影與建築語言（Art Direction）

- **色票基調**：主色 `#2EE6A6` / 建築石材 `#D8D3C8` / 陰影環境光 `#1C2A3A`
- **建築尺度**：遵守 `1 unit = 1 meter`（見 `ARCHITECTURE.md`）
- **天氣與晝夜循環**：引用本區 `environment.yaml`

## 3. 生態怪物與資源循環（Ecology & Drops）

| 怪物名稱 | 等級區間 | 行為模式 | 關鍵掉落素材 |
| :--- | :--- | :--- | :--- |
| 草原角狼 | Lv.1–3 | 群體包抄、撲擊前搖 | 粗製獸皮、碎骨 |
| 遺跡哨兵 | Lv.6–9 | 舉盾格擋、重鎚蓄力 | 鐵礦核、古代齒輪 |

## 4. 本區核心檔案索引

- [環境與光照設定](./environment.yaml)
- [守關首領設計](./boss.md)
- [主線與支線委託](./quest.md)
- [關鍵 NPC 人格檔案](./npc-persona.md)
- [空間聲景與配樂指引](./audio.md)
