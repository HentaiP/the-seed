# The Seed — 開源虛擬世界核心引擎

> 一套零第三方商標的開源虛擬世界核心引擎，將通用內核規範、11 套件 Python SDK（`theseed`）、MCP/Docker 伺服器、Web3D PBR 執行時與 Seed Nexus 跨世界化身轉換協議，與各獨立社群 World-Pack 完全解耦。

- **官方網站**: https://waterdolphinkiller.github.io/the-seed/
- **GitHub 倉庫**: https://github.com/waterdolphinkiller/the-seed
- **授權**: MIT（程式碼、SDK、伺服器、Schema、腳本與測試）；`templates/`、`kernel/*.md`、`nexus/*.md` 另提供 CC BY-SA 4.0
- **快照**: `0ce1940` (2026-12-28) · 1 stars · 11 SDK 套件 · 2 個生態世界

## 前沿核心技術
1. **11 套件跨平台 Python SDK（`theseed`）**: Python 3.11+、零重框架依賴（標準庫 + PyYAML + markdown-it-py）、`O_NOFOLLOW` / Windows handle 釘選安全 I/O、嚴格拒絕重複鍵的單一 JSON 解碼器與 `INVARIANTS.md` 測試鎖定。
2. **MCP 與 Docker 伺服器**: 唯讀／驗證導向的離線 JSON-RPC 2.0 stdio 伺服器 `seed-mcp`（`scaffold_zone` 僅回傳內容、`validate_zone_files` 僅在私有暫存目錄驗證後清除，伺服器端不寫檔；通過後由代理自行寫入），以及支援 HTTP 的 `seed-server` Docker 映像（Linux / macOS / Windows 啟動腳本）。
   - 多人共用世界的玩家 API（`/play/v1`，`seed-server` 提供，預設關閉）、GM 後台 [`server/gm-console`](https://github.com/waterdolphinkiller/the-seed/tree/main/server/gm-console)、網頁文字版 [`clients/web`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/web)、3D 場景的橋接 [`clients/bridge3d`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/bridge3d) 與外殼頁 [`clients/shell`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/shell)。
3. **Web3D PBR 執行時**: Meshopt `.glb` 即時 GPU 9 骨骼自動綁骨、世界空間反重複風化＋接觸陰影 Shader、閒置 0% CPU/GPU 多邊形消散特效，以及零依賴五感潛行登入過場（`dive-login.js`）。
4. **五感物理總線與預判戰鬥**: `sensory-bus.schema.yaml`（視/聽/觸溫/嗅/味五感參數）、`180–450 ms` 前搖動作幀數、`Just Parry` 與 `Switch` 輪換機制。
5. **Seed Nexus Protocol v1.0**: 跨世界熟練度（0–1000）無損映射、貨幣與專屬裝備安全封存、SHA-256 `integrity_hash` 往復校驗。
6. **自動化 IP 防火牆與三系統 CI**: 掃描 9 個核心目錄防止商標污染，並於 Linux / macOS / Windows（Python 3.11 與 3.x）執行完整測試矩陣。

## 開放討論中的 RFC
- [PR #14: feat: 共用世界、玩家 API、網頁客戶端與 GM 後台（0.2.0）](https://github.com/waterdolphinkiller/the-seed/pull/14)
- [PR #13: fix(session): 強化敘事一致性、事實延續與選項差異](https://github.com/waterdolphinkiller/the-seed/pull/13)
- [PR #6: RFC-0001｜角色骨架與動畫格式（Humanoid / VRMA）](https://github.com/waterdolphinkiller/the-seed/pull/6)

## 最新提交紀錄
- `0ce1940` (2026-12-28) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `538286f` (2026-12-27) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `11444f6` (2026-12-26) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `2e53632` (2026-12-25) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `f5f8396` (2026-12-24) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
