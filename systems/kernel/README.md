# Autonomous World Kernel 子系統（`systems/kernel/`）

本目錄對接 [`kernel/KERNEL_SPEC.md`](../../kernel/KERNEL_SPEC.md)，定義世界運行期的**雙進程自治管理架構**，確保任何掛載於 `The Seed` 的大型世界在沒有人工 GM 24 小時介入下，仍能自我修復、動態生成事件並保持生態穩定。

---

## 1. 雙進程架構（Dual-Process Architecture）

| 進程 | 職責 | 執行頻率 | 權限邊界 |
| :--- | :--- | :--- | :--- |
| **Main Process（主監控進程）** | 維持物理法則、經濟總量、生態刷怪平衡、安全區保護與感官安全閾值 | 實時 / 每 5 秒心跳 | 唯讀規則覆寫、可觸發動態調價與疲勞衰減 |
| **Sub Process（防誤判仲裁進程）** | 監控 Main Process 異常波動，防止單一極端事件導致全服物價崩潰或無限刷怪 Bug | 每 60 秒稽核 | 擁有緊急回滾（Rollback）與任務熔斷權 |

---

## 2. 六大內核服務接口

1. **Ecology Balancer（生態平衡器）**：追蹤各區域狩獵密度，過載時自動拉長刷新間隔並提高稀有族群遷移機率。
2. **Economy Sink Monitor（經濟通膨監控）**：記錄每日貨幣產出與回收比（目標區間 `0.92 ～ 1.08`），動態微調 NPC 商店收購價與修補費。
3. **Dynamic Quest Synthesizer（動態事件生成器）**：依據區域生態異常（如某種魔物過度繁殖、商隊遇襲）自動合成臨時支線委託。
4. **Safe-Zone Enforcer（安全區屏障）**：在安全區邊界強制攔截未經同意的 PVP 傷害與惡意碰撞推擠。
5. **Sensory & Accessibility Guard（感官安全守護）**：對應 [`kernel/sensory-bus.schema.yaml`](../../kernel/sensory-bus.schema.yaml)，硬性鎖定最大閃爍頻率、痛覺吸收上限（預設禁止真實生理疼痛回饋）與隨時可喚出的緊急登出指令。
6. **Chronicle Logger（世界編年史記錄器）**：自動記錄首殺紀錄、公會建立、區域解鎖與重大世界事件，供所有世界包網頁端展示。

---

## 3. 世界包配置範例

上述內核服務是設計規格，不是 `world-pack.yaml` 的設定開關。驗證器不接受根鍵 `kernel`。
例如，無魔法世界應在 [`world-pack.yaml`](../../templates/world-pack.yaml) 的 `ruleset` 下設定 `magic_system`，保留其他既有欄位：

```yaml
ruleset:
  magic_system: none
```

可用欄位見[世界包格式](../../kernel/skills/the-seed-kernel/references/world-pack-format.md)。
