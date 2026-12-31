# 🤝 貢獻指南（Contributing Guide — The Seed）

歡迎加入 **The Seed**！無論你是 Three.js / WebGPU 圖形工程師、遊戲數值架構師、Python 工具開發者、AI Agent 玩家，還是準備 Fork 這顆種子打造全新世界的創作者，這裡都有清楚的分工位置。

*English & Japanese contributors are warmly welcome! PRs in Traditional Chinese, English, or Japanese are all accepted.*

---

## 🧭 四種核心參與分工

### 1. 💻 核心引擎與 Web3D 開發（`engine/web3d/`）
- 優化 GPU 程序化綁骨（`glb-rig-loader.js`）、世界座標 PBR 著色器（`pbr-weathering.js`）、光學特效（`optical-vfx.js`）
- 實作 `world-shell.js` 通用世界載入器、WebGPU/TSL、Rapier3D 物理或 SparkJS 高斯潑濺整合
- 所有程式碼皆以 **MIT License** 釋出，請保持零第三方閉源依賴與高相容性

### 2. 🧠 世界核心與跨世界協議設計（`kernel/`、`nexus/`、`systems/`）
- 完善五感物理匯流排欄位（`sensory-bus.schema.yaml`）與通用數值成長曲線（`systems/progression-curve.yaml`）
- 擴充 **The Seed Nexus** 跨世界技能換算矩陣（例如新增「太空機甲」、「深淵探索」、「生活模擬」等目標世界體裁配置）
- 提出架構演進提案（在 [`rfcs/`](./rfcs/) 複製 `0000-template.md` 提交 RFC）

### 3. ⚙️ 自動化工具鏈、校驗與多語翻譯（`scripts/`、`README.*.md`）
- 強化 `scripts/validate_world.py` 與 `scripts/nexus_convert.py`（零依賴 Python 標準庫優先）
- 協助完善繁中、英文、日文及其他語系文件

### 4. 🌍 基於 The Seed 種出你的專屬世界（Fork / World-Pack）
- 不需要把你的特定世界觀塞進 `the-seed` 主倉！請 **獨立建倉或 Fork**，放上 `world-pack.yaml` 與你的區域設定，再到 [`ECOSYSTEM.md`](./ECOSYSTEM.md) 提交 1 行 PR 登記你的世界，即可加入 **The Seed Nexus** 生態系！

---

## ✅ 提交 PR 前檢查清單

1. **嚴守 IP 乾淨紅線**：本核心倉嚴禁包含任何受保護商業商標、官方拆包素材、遊戲截圖或特定作品專有名詞（特定同人世界請放在獨立外部倉庫）。
2. **執行本地驗證與測試**：

   Windows：`clients/bridge3d/dev/test_serve.py` 與 `clients/shell/tools/test_deploy_files.py` 會在暫存目錄建立符號連結。若出現 `WinError 1314`，請在允許的環境啟用 Windows 開發人員模式，或改用具備建立符號連結權限的測試環境，再重跑測試。

   ```bash
   python scripts/validate_world.py
   python scripts/nexus_convert.py --test
   node --check engine/web3d/glb-rig-loader.js
   node --check engine/web3d/pbr-weathering.js
   node --check engine/web3d/optical-vfx.js
   node --test clients/web/tests/*.test.js
   python clients/web/dev/test_fake_play_server.py
   node --test clients/bridge3d/tests/*.test.js
   python clients/bridge3d/dev/test_serve.py
   node --test clients/shell/tests/*.test.js
   python clients/shell/tools/test_deploy_files.py
   node --test server/gm-console/tests/format.test.js
   python server/gm-console/tests/test_console_access.py
   python server/gm-console/tests/test_console_actions.py
   python server/gm-console/tests/test_console_pages.py
   python server/gm-console/tests/test_console_usage.py

   sdk/python/dev-install.sh
   python sdk/python/tests/test_import_direction.py
   python sdk/python/tests/test_fs.py
   python tests/golden/run_golden.py
   python tests/compat/run_compat.py
   ```
3. **如實標註 AI 協作**：若使用 AI 輔助撰寫程式碼或規格，請遵守 [`AI_COLLABORATION.md`](./AI_COLLABORATION.md) 並完成人工審校與測試。
4. **遵循治理法典**：修改既有核心架構或治理規則請參照 [`GOVERNANCE.md`](./GOVERNANCE.md) 的四級修改原則。

---

## 🏅 貢獻者榮譽（Architects of The Seed）
合併首個 PR 後，你的名字將永久銘刻於 [`ARCHITECTS_OF_THE_SEED.md`](./ARCHITECTS_OF_THE_SEED.md)，並可透過 `scripts/generate_nexus_card.py` 鑄造專屬 **The Seed Nexus Architect Passport（SVG 狀態卡）** 貼到個人 GitHub 主頁（詳見 [`docs/REWARDS.md`](./docs/REWARDS.md)）！
