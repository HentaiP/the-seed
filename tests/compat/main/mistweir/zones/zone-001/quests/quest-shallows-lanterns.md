---
quest_id: "q-mw-shallows-lanterns"
title: "淺灘的燈"
type: "side_story"
zone_id: "zone-001"
recommended_level: 2
repeatable: false
prerequisites:
  - "與燈守艾德溫對話，得知蘆葦淺灘那段燈籠線熄了"
flag_rules:
  mw_shallows_relit:
    requires_flags: []
    phases: ["clear_day", "dusk_fog"]
    npc_present: []
    trigger: "玩家帶燈油到蘆葦淺灘，重新點亮熄掉的燈籠"
  mw_beast_driven_off:
    requires_flags: ["mw_shallows_relit"]
    phases: ["lantern_night"]
    excludes_flags: ["mw_beast_slain"]
    trigger: "燈夜時用火光把上岸的水獸逼回水裡"
  mw_beast_slain:
    requires_flags: ["mw_shallows_relit"]
    phases: ["lantern_night"]
    excludes_flags: ["mw_beast_driven_off"]
    trigger: "燈夜時在淺灘擊殺上岸的水獸"
---

# 委託：淺灘的燈

> 蘆葦淺灘那段燈籠線熄了三天，水獸已經走到村口第二戶的門檻。

## 1. 觸發條件與發佈者

- **發佈 NPC**：燈守艾德溫
- **觸發時機**：白晝或起霧時段到燈守塔下。

## 2. 任務階段

1. **補燈**：帶燈油到蘆葦淺灘，重新點亮熄掉的燈籠 → `world_flag.mw_shallows_relit = true`
2. **抉擇**：燈夜時水獸上岸——
   - **驅離**：用火光把牠逼回水裡 → `world_flag.mw_beast_driven_off = true`
   - **擊殺**：在淺灘擊殺 → `world_flag.mw_beast_slain = true`（淺灘的魚會跟著變少）
