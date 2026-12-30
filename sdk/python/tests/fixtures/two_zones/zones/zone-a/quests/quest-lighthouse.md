---
quest_id: "q-a-relic"
title: "燈塔下的銅盤"
type: "side_story"
zone_id: "zone-a"
recommended_level: 1
repeatable: false
prerequisites:
  - "在石燈港的舊燈塔旁找到工具間"
flag_rules:
  relic_found:
    requires_flags: []
    trigger: "玩家在舊燈塔工具間的落灰木箱裡找到那只刻著潮時刻度的銅盤"
  relic_shown:
    requires_flags: ["relic_found"]
    trigger: "玩家把銅盤拿給港邊的船家看"
---

# 委託：燈塔下的銅盤

> 老船家說，燈塔旁的工具間裡還留著一只能讀潮水的銅盤。

## 1. 觸發條件與發佈者

- **發佈 NPC**：港邊的老船家
- **觸發時機**：玩家走到舊燈塔旁。

## 2. 任務階段

1. **找出銅盤**：在工具間的落灰木箱裡找到銅盤 → `world_flag.relic_found = true`
2. **給人過目**：把銅盤拿給港邊的船家看 → `world_flag.relic_shown = true`
