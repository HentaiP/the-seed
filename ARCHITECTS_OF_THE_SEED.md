# 🌱 種子建築師名冊（Architects of The Seed）

> *「只要把種子交給世界，願景就會在無數人的雙手中生根發芽。」*
>
> 本名冊永久銘刻所有為 **`The Seed` 核心引擎、跨世界協議、Web3D 執行時、通用系統規範與生態世界包** 做出實質貢獻的開源建築師。每一份被合併的核心 PR，都會為貢獻者生成並自動升級一張可嵌入 GitHub 主頁的 **Seed Nexus 動態 SVG 通行證**。

---

## 🏛️ 創始與核心架構師（Founding & Core Architects）

| 建築師 | 稱號階級 | 核心職責與貢獻領域 | Nexus 通行證 |
| :--- | :--- | :--- | :--- |
| **[@waterdolphinkiller](https://github.com/waterdolphinkiller)** | `GENESIS SEED`（創始種子建築師） | 創辦 `The Seed` 雙倉分離架構、自治世界內核規範、Seed Nexus 轉換協議、Web3D PBR 執行時與首個生態旗艦世界包 | [查看 SVG 通行證](./docs/cards/waterdolphinkiller.svg) |
| **[@HentaiP](https://github.com/HentaiP)** | `KERNEL MASTER`（內核大建築師 · PR #1） | 打造 `kernel/runtime/` 參考實作、嚴格世界包驗證器、`mistweir` 原創示範世界與 83 項離線測試 | [查看 SVG 通行證](./docs/cards/HentaiP.svg) |

---

## 🌍 認證生態世界創始人（Certified World-Pack Founders）

凡 Fork 或引用 `The Seed` 規範，建立獨立且可驗證（`python kernel/runtime/seed_runtime.py --audit ../my-world --strict` 通過）的外部世界包，經 PR 登記至 [`ECOSYSTEM.md`](./ECOSYSTEM.md) 後，將同步登錄於此榮譽牆！

| 世界包 ID | 創始維護者 | 世界類型 | 倉庫連結 |
| :--- | :--- | :--- | :--- |
| `world-pack-001` | `@waterdolphinkiller` & 社群樓主們 | 百層浮游城動作 RPG 世界 | [`waterdolphinkiller/sao-100-floors`](https://github.com/waterdolphinkiller/sao-100-floors) |

---

## ✨ 如何將你的名字刻上名冊？

1. 提交一份被合併的核心 PR（規範改進、RFC 提案、Web3D Shader/載入器、Nexus 工具、模板或文檔翻譯），或在 [`ECOSYSTEM.md`](./ECOSYSTEM.md) 登記你用 `The Seed` 孵化的新世界。
2. 在 [`docs/builders.json`](./docs/builders.json) 加入你的條目並執行 `python scripts/generate_nexus_card.py`（或由維護者於合併時自動為你生成）。
3. 你的專屬動態 SVG 通行證會永久部署在 `docs/cards/<你的ID>.svg`，可直接貼入你的 GitHub Profile README！詳見 [`docs/REWARDS.md`](./docs/REWARDS.md)。
