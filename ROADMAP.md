# 🗺️ The Seed 開源開發路線圖（Editable Community Roadmap）

> **本路線圖本身也是開源活文檔！** 任何開發者或架構師覺得路線圖可以更好，都可以直接提交 PR 修改本文件，或在 [`rfcs/`](./rfcs/) 發起 RFC 提案與社群共議。

---

## 🟢 Phase 0：核心種子誕生（Core Seed Bootstrap — ✅ 已完成）
- [x] 建立 **Engine / World-Pack 完全分離** 的雙倉架構（零第三方商業 IP 風險）
- [x] 確立 [`kernel/`](./kernel/) 五感物理匯流排、動作戰鬥幀數據與通用世界包 `world-pack.yaml` Schema
- [x] 實作 [`nexus/`](./nexus/) **The Seed Nexus 跨世界角色轉移協議** 與可執行 Python CLI（`scripts/nexus_convert.py` + 3 組單元測試）
- [x] 抽離 MIT 授權瀏覽器 Web3D 核心模組（`glb-rig-loader.js` GPU 9 骨骼自動綁骨、`pbr-weathering.js`、`optical-vfx.js`）
- [x] 落地 7 大通用遊戲系統規格（[`systems/`](./systems/)）、11 套開箱模板（[`templates/`](./templates/)）與繁中／英文／日本語三語首頁
- [x] 對接首個外部社群旗艦世界實例（World #001）

---

## 🔵 Phase 1：多世界聯通與工具鏈完善（Seed Nexus & Tooling — 🚧 進行中）
- [ ] **通用世界包校驗器升級（`scripts/validate_world.py`）**：支援跨倉庫讀取任意 `world-pack.yaml`，自動驗證五感 YAML、NPC 知識邊界、Boss 招式前搖與跨區引用
- [ ] **Seed Nexus 網頁互動轉換器（Web UI）**：讓玩家在瀏覽器匯入／匯出 JSON 角色護照，即時預覽跨體裁技能換算與 SHA-256 簽章
- [ ] **通用 3D 場景載入殼（`engine/web3d/world-shell.js`）**：只要傳入一份 `environment.yaml` + `map.yaml`，就能一鍵在瀏覽器長出對應天空、霧效、地形、HDRI 光照與 WASD 探索角色
- [x] **AI Agent 協作標準接口（MCP / JSON Schema）**：讓任何 LLM / 程式碼代理讀取 `the-seed` 規格即可直接幫社群生成 100% 合規的新區域與測試（2026-12：Python SDK、`seed-server`、kernel skill 已進）
- [ ] **共用世界與玩家 API**：多位玩家在同一個世界遊玩，文字與 3D 客戶端用同一組 API。規格（Draft）：[RFC-0002](./rfcs/0002-cross-zone-save.md)、[RFC-0003](./rfcs/0003-shared-world.md)、[RFC-0004](./rfcs/0004-play-api.md)、[RFC-0005](./rfcs/0005-until-flags.md)、[RFC-0006](./rfcs/0006-public-npcs.md)
- [ ] 招募第 2、第 3 個不同體裁的外部社群世界（奇幻空島、深淵探索、科幻軌道站）完成真實跨世界角色互轉測試（第 2 個已登錄：Townplace #002）

---

## 🟣 Phase 2：2026–2027 頂級 Web 3D 引擎進化（WebGPU & Hybrid Splatting）
- [ ] **Three.js WebGPU + TSL（Three Shading Language）渲染後端**：自動降級 WebGL2，釋放高階光影與海量植被效能
- [ ] **Rust / WASM 物理引擎整合（Rapier3D）**：精準地形碰撞、刀劍受擊判定與剛體物理，確保 60fps 零卡頓
- [ ] **混合 3D Gaussian Splatting（SparkJS `.spz`）支援**：近景互動區使用 Meshopt `.glb`、遠景超大型城市群使用高斯潑濺，實現電影級視野
- [ ] **開源 WebRTC / WebSocket 輕量多人連線協議（Seed-Net）**：讓不同 Seed 世界支援基礎多人同屏探索與共鬥 Switch 協作

---

## 🌌 Phase 3：全感官硬體抽象層（Future Full-Sensory HAL）
- [ ] 定義開放式 **Sensory Output Adapter（感官輸出轉接層）**：將 `sensory-bus.schema.yaml` 中的溫濕風嗅觸聲參數標準化輸出給未來的 XR 頭顯、觸覺背心（Haptics）、空間音訊引擎與次世代腦機潛行硬體
- [ ] 建立完全去中心化的 **The Seed Nexus 聯邦註冊網**，讓所有開源世界真正成為一座永不關閉、無人能壟斷的星海。
