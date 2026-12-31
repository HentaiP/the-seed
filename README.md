# 🌱 The Seed — 開源虛擬世界核心引擎（Open-Source Virtual World Kernel）

<p align="center">
  <strong>繁體中文</strong> |
  <a href="./README.en.md">English</a> |
  <a href="./README.ja.md">🇯🇵 日本語</a>
  &nbsp;·&nbsp;
  <a href="https://waterdolphinkiller.github.io/the-seed/">🌐 官方首頁</a>
  &nbsp;·&nbsp;
  <a href="./ARCHITECTURE.md">📐 架構白皮書</a>
  &nbsp;·&nbsp;
  <a href="./ROADMAP.md">🗺️ 開放路線圖</a>
  &nbsp;·&nbsp;
  <a href="./systems/CORE_MECHANICS_SPEC.md">⚙️ 核心機制總綱</a>
  &nbsp;·&nbsp;
  <a href="./nexus/NEXUS_PROTOCOL.md">🌐 跨世界轉換協議</a>
  &nbsp;·&nbsp;
  <a href="./docs/REWARDS.md">🏅 建築師通行證</a>
  &nbsp;·&nbsp;
  <a href="./ECOSYSTEM.md">🌍 生態世界名錄</a>
  &nbsp;·&nbsp;
  <a href="https://discord.gg/B5aDevWKFs">💬 Discord 社群</a>
</p>

<p align="center">
  <a href="https://discord.gg/B5aDevWKFs"><img src="https://img.shields.io/badge/Discord-加入開發者社群-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join Official Discord" /></a>
  <img src="https://img.shields.io/badge/License-MIT%20%2F%20CC%20BY--SA%204.0-2EE6A6?style=for-the-badge" alt="Dual License" />
  <img src="https://img.shields.io/badge/IP%20Firewall-100%25%20Trademark--Free-F5C451?style=for-the-badge" alt="100% Trademark-Free" />
  <img src="https://img.shields.io/badge/Runtime-Web3D%20PBR%20%2F%20Seed%20Nexus%20v1.0-3FE0FF?style=for-the-badge" alt="Web3D PBR & Seed Nexus" />
  <img src="https://img.shields.io/badge/Governance-Open%20RFC%20%26%20Community%20Roadmap-A76BFF?style=for-the-badge" alt="Open RFC Governance" />
</p>

> *「一顆完全免費、開放原始碼的世界種子——任何人都能以它為核心，搭建屬於自己的百層浮游城、無縫奇幻大陸或科幻邊境，並讓玩家的角色在彼此的世界之間自由往返。」*

---

## 🧭 專案願景：為什麼 `The Seed` 誕生？

大型虛擬世界計畫常卡在兩件事：每個團隊都得重造同一套輪子（戰鬥數值、3D 載入器、地圖與任務格式），或者核心引擎和特定題材的版權綁在一起，難以長期維護。

**`The Seed`** 把這件事拆成兩層：**核心引擎** 與 **獨立世界包（World-Packs）**：

1. **核心本體零版權風險**：本倉庫只放原創的內核規範、數學公式、跨世界轉換協議、Web3D PBR 執行時與 11 份標準模板（10 個核心範本＋敘事層搭檔 `persona.md`），**不含任何第三方商標或特定作品專有名詞**。
2. **Fork 就能開始**：Fork 本倉庫，或在自己的專案引用 `world-pack.yaml`，就能做出百層爬塔 RPG、修仙界、星際戰場或社交空間。
3. **世界彼此互聯（Seed Nexus）**：兩座世界都遵守 `Seed Nexus` 協議時，玩家的角色可以帶著身分、外觀、稱號與技能熟練度，以簽章的 JSON 封包互相往來（技能依目標世界的轉換設定換算；貨幣與世界專屬物品留在原世界）。

---

## 🧩 八大核心模組詳細分工（Division of Labor）

不管你是後端、3D 著色器、數值、世界觀、AI 工具還是翻譯，都能認領對應的模組：

| 模組領域 | 對應目錄 / 核心文件 | 負責範疇 | 歡迎認領角色 |
| :--- | :--- | :--- | :--- |
| **1. 自治世界內核（Kernel）** | [`kernel/`](./kernel/) · [`systems/kernel/`](./systems/kernel/README.md) | 雙進程自治生態平衡、感官安全總線（痛覺上限/防光敏/緊急登出）、物理與安全區規則 | 系統架構師、後端工程師 |
| **2. 跨世界轉換網（Seed Nexus）** | [`nexus/`](./nexus/) · [`scripts/nexus_convert.py`](./scripts/nexus_convert.py) | 跨世界角色化身轉換協議、熟練度權重映射、跨題材裝備安全封存與轉換 CLI | 協議設計者、Python/Rust 開發者 |
| **3. 通用核心數值與系統** | [`systems/`](./systems/) · [`progression-curve.yaml`](./systems/progression-curve.yaml) | Lv.1–100 成長公式、預判動作戰鬥幀數、彈反與 Switch 輪換、多血條首領、公會與反通膨經濟 | 數值策劃、戰鬥系統設計師 |
| **4. Web3D 視覺執行時** | [`engine/web3d/`](./engine/web3d/) · [`docs/techniques/`](./docs/techniques/web3d-world-pack-techniques.md) | 自動人形綁骨載入器、世界空間 PBR 風化反重複 Shader、光學粒子、多邊形消散特效與世界包效能/環境技法筆記 | Three.js / WebGPU / GLSL 工程師 |
| **5. 10 核心＋1 搭檔開創模板** | [`templates/`](./templates/) · [`templates/README.md`](./templates/README.md) | 10 個核心範本（`world-pack`、區域、環境、首領、技能、道具、任務、NPC 卡、公會、空間聲景）＋敘事層搭檔 `persona.md` | 世界觀設計師、文檔架構師 |
| **6. 自動化校驗與榮譽工具** | [`scripts/`](./scripts/) · [`.github/workflows/`](./.github/workflows/validate.yml) | 世界包 Schema 自動驗證器、單元測試、Seed Nexus 建築師 SVG 通行證生成器 | DevOps、自動化腳本開發者 |
| **7. 開放治理與外部生態世界** | [`GOVERNANCE.md`](./GOVERNANCE.md) · [`rfcs/`](./rfcs/) · [`ECOSYSTEM.md`](./ECOSYSTEM.md) | 開放 RFC 提案評審、社群路線圖修訂、認證獨立外部世界包（World-Packs）登錄 | 社群維護者、世界創始人 |
| **8. Python SDK、伺服器、客戶端與代理技能** | [`sdk/python/`](./sdk/python/) · [`server/`](./server/README.md) · [`server/gm-console/`](./server/gm-console/README.md) · [`clients/web/`](./clients/web/README.md) · [`clients/bridge3d/`](./clients/bridge3d/README.md) · [`clients/shell/`](./clients/shell/README.md) · [`docs/MCP.md`](./docs/MCP.md) · [`kernel/skills/the-seed-kernel/`](./kernel/skills/the-seed-kernel/SKILL.md) | 11 個 `theseed` 套件（Python 3.11+）、`seed` / `seed-mcp` CLI、伺服器（MCP over HTTP、多人共用世界的玩家 API、Docker 映像）、GM 後台、網頁文字版、3D 場景的橋接與外殼頁、AI 代理核心技能 | Python / MCP / 後端與前端開發者 |

---

## 📚 六大核心設計與工程聖經（Core Bibles）

動手前花 3 分鐘看過這六份，人類和 AI 協作者就有一樣的基準：

| 聖經文件 | 核心內容 | 適用對象 |
| :--- | :--- | :--- |
| **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** | 引擎與世界包四層邊界圖、公制 `1 unit = 1 meter` 尺度與版權防火牆規則 | 全體開發者與世界創始人 |
| **[`kernel/KERNEL_SPEC.md`](./kernel/KERNEL_SPEC.md)** | 自治世界內核雙進程架構、反刷怪疲勞、動態事件與安全守護硬標準 | 系統與後端工程師 |
| **[`nexus/NEXUS_PROTOCOL.md`](./nexus/NEXUS_PROTOCOL.md)** | Seed Nexus 跨世界化身轉換協議、屬性與熟練度無損映射演算法 | 協議與工具開發者 |
| **[`systems/CORE_MECHANICS_SPEC.md`](./systems/CORE_MECHANICS_SPEC.md)** | 經驗/血量/減傷公式、四段動作幀數、`Just Parry`、`Switch` 與五級 NPC 分層 | 數值策劃、戰鬥程式、關卡作者 |
| **[`ROADMAP.md`](./ROADMAP.md)** | 四階段演進藍圖（Phase 0 核心 → Phase 1 世界殼 → Phase 2 WebGPU/物理 → Phase 3 感官 HAL） | **任何人皆可發 PR 修改！** |
| **[`AI_COLLABORATION.md`](./AI_COLLABORATION.md)** | 人類主導策展原則與四條不可逾越紅線（反灌水、反幻覺、反侵權、必跑校驗） | 使用 AI 協作工具的貢獻者 |

---

## 🏛️ 開放治理與四種參與方式（Open Governance）

`The Seed` 是整個開源社群的：路線圖與規格對所有人開放，沒有單人獨裁。

1. **修路線圖或提 RFC**：有更好的想法？複製 [`rfcs/0000-template.md`](./rfcs/0000-template.md) 提設計案，或直接 PR 補 [`ROADMAP.md`](./ROADMAP.md)。
2. **強化核心引擎與 Web3D**：改 `engine/web3d/` 的 PBR 材質、WebGPU 支援、物理引擎對接，或 `scripts/nexus_convert.py` 的轉換演算法。
3. **完善 `systems/` 與 `templates/`**：補新的動作流派、生活技能經濟模型、空間音訊規格或多語言本地化。
4. **孵化你自己的 World-Pack**：建一個獨立世界倉庫，放上驗證通過的 `world-pack.yaml`，PR 登錄到 [`ECOSYSTEM.md`](./ECOSYSTEM.md) 成為官方認證世界創始人！

詳細提交流程、本地驗證指令與 PR 標準在 **[`CONTRIBUTING.md`](./CONTRIBUTING.md)** 與 **[`GOVERNANCE.md`](./GOVERNANCE.md)**。

---

## 🏅 貢獻者榮譽與動態 SVG 通行證（Architects of The Seed）

每一位合併核心 PR 或孵化認證世界包的貢獻者，名字都會永久銘刻在 **[`ARCHITECTS_OF_THE_SEED.md`](./ARCHITECTS_OF_THE_SEED.md)**，並自動獲發一張可嵌入 GitHub 個人主頁的 **Seed Nexus 建築師動態 SVG 通行證**（四階榮譽：`GENESIS` / `KERNEL_MASTER` / `WORLD_FOUNDER` / `SEED_BUILDER`，詳見 [`docs/REWARDS.md`](./docs/REWARDS.md)）：

<p align="center">
  <a href="./ARCHITECTS_OF_THE_SEED.md">
    <img src="./docs/cards/waterdolphinkiller.svg" alt="Seed Nexus Architect Passport Card" width="620" />
  </a>
</p>

---

## 📂 完整倉庫目錄結構（Repository Map）

```text
the-seed/
├── README.md / README.en.md / README.ja.md   # 繁中 / 英文 / 日文三語旗艦入口
├── ARCHITECTURE.md                           # 引擎 vs. 世界包四層架構與 IP 防火牆白皮書
├── ROADMAP.md                                # 社群開放共編四階段演進路線圖
├── GOVERNANCE.md                             # 開放 RFC 治理章程與共識原則
├── CONTRIBUTING.md                           # 四種參與角色、本地驗證指令與 PR 清單
├── AI_COLLABORATION.md                       # AI 協作守則與四條品質紅線
├── ARCHITECTS_OF_THE_SEED.md                 # 種子建築師永久榮譽名冊
├── ECOSYSTEM.md                              # 外部獨立認證世界包（World-Packs）總名錄
├── LICENSE                                   # 雙重開源授權（MIT + CC BY-SA 4.0）
│
├── kernel/                                   # 自治內核與安全總線機器可讀 Schema
│   ├── KERNEL_SPEC.md
│   ├── sensory-bus.schema.yaml
│   ├── combat-physics.schema.yaml
│   ├── world-pack.schema.yaml
│   ├── runtime/                              # 舊入口（seed_runtime.py、boundary_probe.py）與 mistweir 範例世界包
│   └── skills/the-seed-kernel/               # 核心層的 AI 代理技能：SKILL.md＋references/（世界包、驗證、遊玩、MCP、伺服器、SDK 規則；其他層之後各自補上）
│
├── sdk/python/                               # Python SDK（theseed 命名空間，11 個套件，Python 3.11+）
│   ├── README.md                             # SDK 套件總覽與用法說明
│   ├── INVARIANTS.md                         # 引擎不變量與對應測試對照表
│   ├── theseed-core / theseed-fs / theseed-pack / theseed-world
│   ├── theseed-llm / theseed-memory / theseed-session / theseed-probe
│   ├── theseed-nexus / theseed-mcp
│   └── the-seed/                             # theseed.cli：seed、seed-mcp
│
├── server/                                   # seed-server：MCP over HTTP、多人共用世界的玩家 API（/play/v1）、Docker（README.md、run_linux.sh / run_mac.sh / run_windows.ps1）
├── server/gm-console/                        # GM 後台：健康、用量與紀錄，另一個行程
├── clients/web/                              # 網頁文字客戶端（玩家 API /play/v1；純靜態、零依賴）＋本機假伺服器
├── clients/bridge3d/                         # 本站頁面用的 3D 橋接模組（同一組 /play/v1；不含繪圖、不碰 DOM）＋兩個來源的開發伺服器
├── clients/shell/                            # 3D 場景的外殼頁：登入與對話在這裡，場景在另一個來源的 iframe；含給場景作者的接頭與部署核對工具
│
├── nexus/                                    # Seed Nexus 跨世界化身轉換協議
│   ├── NEXUS_PROTOCOL.md
│   └── character-conversion.schema.json
│
├── systems/                                  # 通用虛擬世界核心系統規範（100% 零侵權）
│   ├── CORE_MECHANICS_SPEC.md                # 等級/血量/戰鬥幀數/NPC/反疲勞總綱
│   ├── progression-curve.yaml                # Zone 1-100 機器可讀基準數值曲線
│   ├── kernel/README.md                      # 雙進程自治內核與經濟平衡
│   ├── combat/README.md                      # 預判動作戰鬥、彈反、Switch 與狀態異常
│   ├── skills/README.md                      # 無職業武器熟練度與生活技能樹
│   ├── items/README.md                       # 五階稀有度、鍛造耐久、傳送媒介與 Nexus 規則
│   ├── bosses/README.md                      # 多段血條首領、體型威壓與階段覺醒
│   ├── characters/README.md                  # Web3D 人形骨骼、掛點與化身契約
│   └── guilds/README.md                      # 四類公會原型、陣營聲望與倉庫審計
│
├── engine/web3d/                             # 瀏覽器即時 3D 執行時模組（MIT）
│   ├── dive-login.js                         # 零依賴全感官帳號登入＋五感校準＋彩虹光環潛行過場
│   ├── glb-rig-loader.js                     # 自動人形骨骼綁定與武器掛點載入器
│   ├── pbr-weathering.js                     # 世界空間反重複 PBR 風化與接觸陰影 Shader
│   └── optical-vfx.js                        # 劍技光軌、彈反火星與多邊形消散特效
│
├── templates/                                # 11 份世界開創標準模板（10 核心＋persona.md 搭檔，CC BY-SA 4.0）
│   ├── README.md                             # 模板說明與選填欄位索引
│   ├── world-pack.yaml                       # 世界包根設定清單
│   ├── zone-README.md                        # 區域 / 樓層總覽模板
│   ├── environment.yaml                      # 光照、HDRI、氣候與地形設定
│   ├── boss.md                               # 多血條守關首領設計模板
│   ├── skill.yaml                            # 動作技能幀數與光軌設定
│   ├── item.md                               # 武器 / 防具 / 道具設定模板
│   ├── quest.md                              # 多結局任務與世界旗標模板
│   ├── npc-persona.md                        # 深度人格 NPC 檔案模板
│   ├── persona.md                            # 敘事層人格檔案模板
│   ├── guild.md                              # 公會與社群勢力模板
│   └── audio.md                              # 互動配樂與空間聲景模板
│
├── rfcs/                                     # 開放架構提案（Request for Comments）
│   ├── 0000-template.md
│   ├── 0002-cross-zone-save.md               # 跨區存檔與共用旗標
│   ├── 0003-shared-world.md                  # 多人共用世界
│   ├── 0004-play-api.md                      # 玩家 API（seed-server /play）
│   ├── 0005-until-flags.md                   # 到某個旗標成立為止（until_flags）
│   ├── 0006-public-npcs.md                   # 作者標記「眾所周知」的 NPC
│   ├── 0007-world-events.md                  # 世界自己發生的事：作息、時期、報時、天氣、事件
│   ├── 0008-world-clock.md                   # 世界時鐘的步調，和同一區很多人
│   └── 0009-any-of-flags.md                  # 好幾個旗標有一個成立就行（requires_any_flags）
│
├── scripts/                                  # 零依賴驗證、轉換與榮譽自動化腳本
│   ├── validate_world.py                     # 核心完整度與世界包校驗器
│   ├── nexus_convert.py                      # Seed Nexus 跨世界化身轉換 CLI + 單元測試
│   ├── generate_nexus_card.py                # 建築師動態 SVG 通行證生成器
│   ├── seed_mcp.py                           # MCP stdio 伺服器（seed-mcp 的舊入口）
│   └── test_seed_mcp.py                      # MCP stdio 伺服器測試
│
├── seed/profiles/                            # 轉換設定檔（social_crafting_v1）
├── tests/                                    # golden 回合、compat 相容與 fixtures
│
└── docs/                                     # 文檔、榮譽名冊、動態 SVG 卡片與技法筆記
    ├── MCP.md
    ├── REWARDS.md
    ├── builders.json
    ├── cards/
    │   ├── HentaiP.svg
    │   └── waterdolphinkiller.svg
    └── techniques/
        └── web3d-world-pack-techniques.md    # Web3D 世界包效能與環境技法筆記 v0.1
```

---

## ⚡ 5 分鐘快速上手（Quickstart）

### 方式 A：驗證核心引擎並試跑跨世界角色轉換

```bash
git clone https://github.com/waterdolphinkiller/the-seed.git
cd the-seed

# 0. 安裝 PyYAML（讀 YAML）與 markdown-it-py（讀各區的 README）；其餘都是標準函式庫
python -m pip install pyyaml "markdown-it-py>=4.3,<5"

# 1. 驗證核心結構、系統規範與 10 個核心模板完整度
python scripts/validate_world.py

# 2. 執行 Seed Nexus 跨世界角色轉換自檢測試
python scripts/nexus_convert.py --test

# 3. 試跑一次示範轉換（奇幻近戰世界 → 科幻射擊世界）
python scripts/nexus_convert.py --demo

# 4. 重新生成所有種子建築師的動態 SVG 通行證
python scripts/generate_nexus_card.py
```

### 方式 B：用 `The Seed` 孵化你的獨立世界包（World-Pack）

1. 建立屬於你的獨立 GitHub 倉庫（任何世界觀皆可：中世紀浮游城、東方修仙、賽博龐克或深海遺跡）。
2. 複製 [`templates/world-pack.yaml`](./templates/world-pack.yaml) 到你的倉庫根目錄並填寫世界元資料與規則參數。
3. 使用 `templates/` 底下的區域、首領、技能與 NPC 模板開始創作，或直接引入 `engine/web3d/` 在瀏覽器內即時渲染 3D 場景（效能與環境實作參考：[`docs/techniques/web3d-world-pack-techniques.md`](./docs/techniques/web3d-world-pack-techniques.md)）。
4. 發一個 PR 將你的世界登記進 [`ECOSYSTEM.md`](./ECOSYSTEM.md)，即可加入 `Seed Nexus` 互聯網並獲得 **世界孵化者（WORLD_FOUNDER）** SVG 通行證！

### 方式 C：Python SDK 與 MCP 伺服器

```bash
sdk/python/dev-install.sh                     # 以 editable 安裝 11 個套件（Windows：sdk\python\dev-install.ps1）

seed validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
seed audit kernel/runtime/examples/mistweir --strict
seed play <zone> --pack-root <pack> --base-url <url> --model <name>   # 金鑰只從 SEED_LLM_API_KEY 讀
seed-mcp --root kernel/runtime/examples/mistweir
```

SDK 總覽：[`sdk/python/README.md`](./sdk/python/README.md) · 不變量清單：[`sdk/python/INVARIANTS.md`](./sdk/python/INVARIANTS.md) · MCP 說明：[`docs/MCP.md`](./docs/MCP.md) · AI 代理技能：[`kernel/skills/the-seed-kernel/SKILL.md`](./kernel/skills/the-seed-kernel/SKILL.md)。

Docker 伺服器：`server/run_linux.sh <packs> <config> <data>`（macOS：`server/run_mac.sh`、Windows：`server/run_windows.ps1`）；細節看 [`server/README.md`](./server/README.md)。

多人共用世界：同一個伺服器開啟玩家 API（`/play/v1`，預設關閉）後，玩家用[網頁文字版](./clients/web/README.md)或 [3D 場景外殼頁](./clients/shell/README.md)遊玩，營運者用 [GM 後台](./server/gm-console/README.md)看健康、用量與紀錄。

---

## 🌍 生態世界名錄（Powered by The Seed）

外部世界包皆為**完全獨立運作的社群倉庫**，與本引擎維持嚴格的法律與架構隔離：

| 編號 | 外部社群世界倉庫 | 類型 | 狀態 |
| :--- | :--- | :--- | :--- |
| **World-Pack #001** | [`waterdolphinkiller/sao-100-floors`](https://github.com/waterdolphinkiller/sao-100-floors) | 非商業同人百層浮游城動作 RPG 共創世界（已點亮 28+ 層，含瀏覽器 3D 實機 Demo） | 🟢 活躍運行中 |
| **World-Pack #002** | [`kttcat/ProjectGO`](https://github.com/kttcat/ProjectGO)（Townplace） | 都市奇幻（Urban Fantasy）群島・社交製作聚落 | 🟢 活躍運行中 |
| **World-Pack #003+** | *等待你的世界加入！* | 奇幻 / 科幻 / 修仙 / 原創冒險世界 | 🌱 歡迎發 PR 登記至 [`ECOSYSTEM.md`](./ECOSYSTEM.md) |

---

## ⚖️ 雙重開源授權與純淨版權聲明（Dual License & Clean IP）

- **引擎代碼、協議、Schema、SDK、伺服器、客戶端、腳本與測試**（`kernel/`、`nexus/`、`engine/`、`scripts/`、`sdk/`、`server/`、`clients/`、`tests/`）：採用 **[MIT License](./LICENSE)**（`sdk/python/`、`server/seed-server/` 與 `server/gm-console/` 共 13 份 `pyproject.toml` 皆標記 `license = "MIT"`），免費商用與非商用皆可自由使用、修改與二次分發。
- **世界建構模板與核心規格文件**（`templates/`、`kernel/*.md`、`nexus/*.md`）：依 [`LICENSE`](./LICENSE) 額外提供 **CC BY-SA 4.0** 授權，鼓勵社群持續演化並共享改良成果。
- **嚴格 IP 防火牆**：`The Seed` 本身是 100% 原創、無任何第三方註冊商標的通用虛擬世界引擎；所有衍生或同人題材世界包均存放於外部獨立倉庫，並由各世界維護者自行承擔其內容合規責任。
