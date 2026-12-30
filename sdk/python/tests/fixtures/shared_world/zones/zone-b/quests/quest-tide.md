---
quest_id: "q-b-tide"
title: "潮時石的刻痕"
type: "side_story"
zone_id: "zone-b"
recommended_level: 2
repeatable: false
prerequisites:
  - "帶著從石燈港找到的潮時銅盤到望潮集"
flag_rules:
  tide_message_delivered:
    requires_flags: ["zone-a/relic_found"]
    trigger: "玩家帶著銅盤走到潮時石前，把盤上的刻痕與石上的記號對上"
  tide_message_refused:
    excludes_flags: ["zone-a/keepsake_received"]
    trigger: "玩家沒有帶著潮紋貝殼，兩手空空來到潮時石前，只憑記憶說出潮時"
  tide_bell_tolled:
    scope: "world"
    requires_flags: []
    trigger: "玩家在潮時石旁敲響那座潮鐘"
  keepsake_shown:
    requires_flags: ["zone-a/keepsake_received"]
    trigger: "玩家把石燈港老船家給的潮紋貝殼拿給潮時石旁的人看"
---

# 委託：潮時石的刻痕

> 潮時石上的刻痕和對岸那隻銅盤是同一套記號，沒有銅盤就對不出來。

## 1. 觸發條件與發佈者

- **發佈 NPC**：望潮集的攤販
- **觸發時機**：玩家走到潮時石前。

## 2. 任務階段

1. **對上刻痕**：帶著銅盤比對潮時石 → `world_flag.tide_message_delivered = true`
2. **憑記憶報潮時**：沒有銅盤，只憑記憶說出潮時 → `world_flag.tide_message_refused = true`
3. **敲響潮鐘**：敲響潮時石旁那座潮鐘 → `world_flag.tide_bell_tolled = true`
4. **出示信物**：把潮紋貝殼拿給潮時石旁的人看 → `world_flag.keepsake_shown = true`
