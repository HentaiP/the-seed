# The Seed — オープンソース仮想世界コアエンジン

> 汎用コアエンジン仕様・11パッケージ構成の Python SDK（`theseed`）・MCP/Docker サーバー・Web3D PBR ランタイム・Seed Nexus クロスワールド変換プロトコルを、独立したコミュニティ World-Pack から分離した商標クリーンなオープンソース仮想世界基盤。

- **サイト**: https://waterdolphinkiller.github.io/the-seed/ja/
- **リポジトリ**: https://github.com/waterdolphinkiller/the-seed
- **ライセンス**: MIT（コード・SDK・サーバー・スキーマ・テスト）。`templates/`・`kernel/*.md`・`nexus/*.md` は CC BY-SA 4.0 でも利用可能
- **スナップショット**: `c3560cc` (2026-12-30) · 1 stars · SDK 11 パッケージ · 認定ワールド 2 件

## 主要テクノロジー
1. **11パッケージ Python SDK（`theseed`）**: Python 3.11+、標準ライブラリ＋PyYAML＋markdown-it-py のみ、`O_NOFOLLOW` / Windows ハンドル固定の安全な I/O、重複キー拒否 JSON デコーダ、`INVARIANTS.md` で全不変量をテスト保証。
2. **MCP & Docker サーバー**: 読み取り／検証専用のオフライン JSON-RPC 2.0 stdio `seed-mcp`（`scaffold_zone` は内容を返すだけ、`validate_zone_files` は一時検証のみでサーバー側は書き込まず、合格後にエージェントが書き込み）、HTTP 対応 Docker イメージ `seed-server`。
   - 共有ワールドのプレイヤー API（`/play/v1`、`seed-server` が提供、既定では無効）、GM コンソール [`server/gm-console`](https://github.com/waterdolphinkiller/the-seed/tree/main/server/gm-console)、Web テキスト版 [`clients/web`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/web)、3D シーン用のブリッジ [`clients/bridge3d`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/bridge3d) とシェルページ [`clients/shell`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/shell)。
3. **Web3D PBR ランタイム**: Meshopt `.glb` GPU 9ボーン自動スキニング、ワールド空間 PBR 風化シェーダー、アイドル負荷0%の光学破片エフェクト、依存ゼロの五感ダイブログイン（`dive-login.js`）。
4. **五感物理バス＆予兆戦闘**: 視覚・聴覚・温冷触覚・嗅覚・味覚の `sensory-bus.schema.yaml` と `180–450 ms` 予兆アクション戦闘フレーム。
5. **Seed Nexus Protocol v1.0**: 熟練度（0–1000）マッピング、通貨・固有装備の隔離保管、SHA-256 `integrity_hash` による往復整合性。

## 公開中の RFC
- [PR #13: fix(session): 強化敘事一致性、事實延續與選項差異](https://github.com/waterdolphinkiller/the-seed/pull/13)
- [PR #6: RFC-0001｜角色骨架與動畫格式（Humanoid / VRMA）](https://github.com/waterdolphinkiller/the-seed/pull/6)

## 最新コミット
- `c3560cc` (2026-12-30) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `2e6816f` (2026-12-30) Merge pull request #14 from HentaiP/feat/shared-world-pr
- `5c04c57` (2026-12-30) Serialize taking and withdrawing an operator command from the inbox
- `18e5dc4` (2026-12-30) Give slow runners longer to reach the points the thread tests wait for
- `d270aa8` (2026-12-30) Keep a successful write distinct from an error reading its outcome
