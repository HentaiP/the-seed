# 🌱 The Seed — オープンソース仮想世界コアエンジン（Open-Source Virtual World Kernel）

<p align="center">
  <a href="./README.md">繁體中文</a> |
  <a href="./README.en.md">English</a> |
  <strong>🇯🇵 日本語</strong>
  &nbsp;·&nbsp;
  <a href="./ARCHITECTURE.md">📐 アーキテクチャ</a>
  &nbsp;·&nbsp;
  <a href="./ROADMAP.md">🗺️ ロードマップ</a>
  &nbsp;·&nbsp;
  <a href="./systems/CORE_MECHANICS_SPEC.md">⚙️ コア仕様書</a>
  &nbsp;·&nbsp;
  <a href="./nexus/NEXUS_PROTOCOL.md">🌐 Seed Nexus</a>
  &nbsp;·&nbsp;
  <a href="./docs/REWARDS.md">🏅 建築家パスポート</a>
  &nbsp;·&nbsp;
  <a href="./ECOSYSTEM.md">🌍 エコシステム</a>
  &nbsp;·&nbsp;
  <a href="https://discord.gg/B5aDevWKFs">💬 Discord コミュニティ</a>
</p>

<p align="center">
  <a href="https://discord.gg/B5aDevWKFs"><img src="https://img.shields.io/badge/Discord-公式コミュニティに参加-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join Official Discord" /></a>
  <img src="https://img.shields.io/badge/License-MIT%20%2F%20CC%20BY--SA%204.0-2EE6A6?style=for-the-badge" alt="Dual License" />
  <img src="https://img.shields.io/badge/IP%20Firewall-100%25%20Trademark--Free-F5C451?style=for-the-badge" alt="100% Trademark-Free" />
  <img src="https://img.shields.io/badge/Runtime-Web3D%20PBR%20%2F%20Seed%20Nexus%20v1.0-3FE0FF?style=for-the-badge" alt="Web3D PBR & Seed Nexus" />
  <img src="https://img.shields.io/badge/Governance-Open%20RFC%20%26%20Community%20Roadmap-A76BFF?style=for-the-badge" alt="Open RFC Governance" />
</p>

> *「完全に無料でオープンな『世界の種子』——誰もがこれを基盤に、自分だけの100層浮遊城や幻想大陸、SFフロンティアを創り出し、プレイヤーの分身を異なる世界同士で行き来させることができる。」*

---

## 🧭 ビジョン：なぜ `The Seed` を創ったのか？

大規模な仮想世界プロジェクトは、「毎回ゼロから戦闘数式や3D基盤を作り直す負担」または「コアエンジンと特定IPの混在による権利リスク」のどちらかで停滞しがちです。

**`The Seed`** は、**「クリーンな汎用コアエンジン × 独立ワールドパック（World-Packs）」の完全分離アーキテクチャ**を採用しています：

1. **商標クリーンなコア**：本リポジトリにはオリジナルのカーネル仕様・数式・クロスワールド変換プロトコル・Web3D PBRランタイム・11種のテンプレートだけを置き、第三者の商標や特定作品の固有名詞は含みません。
2. **Fork すれば始められる**：独立したリポジトリに `world-pack.yaml` を置けば、塔攻略RPG・ファンタジー世界・SFアリーナ・ソーシャルハブまで作れます。
3. **世界をつなぐ（Seed Nexus）**：`Seed Nexus` プロトコルに準拠する二つの世界なら、プレイヤーのアバターが ID・外見・称号・スキル熟練度を署名付き JSON パケットで持ち運べます（熟練度は移動先の変換プロファイルで換算され、通貨とワールド固有アイテムは元の世界に残ります）。

---

## 🧩 7大コアモジュールと分担マップ（Division of Labor）

| モジュール領域 | ディレクトリ / 仕様書 | 担当範囲 | 歓迎するコントリビューター |
| :--- | :--- | :--- | :--- |
| **1. 自律世界カーネル** | [`kernel/`](./kernel/) · [`systems/kernel/`](./systems/kernel/README.md) | 2プロセス自律生態管理、感覚安全バス（痛覚上限・緊急ログアウト）、安全圏保護 | システム・バックエンド設計者 |
| **2. Seed Nexus 変換網** | [`nexus/`](./nexus/) · [`scripts/nexus_convert.py`](./scripts/nexus_convert.py) | 異世界アバター変換スキーマ、熟練度マッピング、装備隔離変換CLI | プロトコル・Python/Rust 開発者 |
| **3. 汎用RPGシステム仕様** | [`systems/`](./systems/) · [`progression-curve.yaml`](./systems/progression-curve.yaml) | Lv.1〜100成長曲線、予兆型アクション戦闘フレーム、ジャストパリィ、スイッチ交代、多段ボス | 数値企画・バトルシステム設計者 |
| **4. Web3D PBR ランタイム** | [`engine/web3d/`](./engine/web3d/) | 人型オートリグ読込、ワールド空間PBRウェザリング、斬撃軌跡＆ポリゴン消滅演出 | Three.js / WebGPU / GLSL 開発者 |
| **5. 11種の即戦力テンプレート** | [`templates/`](./templates/) | `world-pack`・エリア・環境・ボス・スキル・アイテム・クエスト・NPC・ギルド・音響 | 世界観デザイナー・技術ライター |
| **6. 自動検証＆表彰ツール** | [`scripts/`](./scripts/) · [`.github/workflows/`](./.github/workflows/validate.yml) | 世界パック自動バリデータ、単体テスト、動的SVGパスポート生成器 | DevOps・ツール開発者 |
| **7. オープンガバナンス＆生態系** | [`GOVERNANCE.md`](./GOVERNANCE.md) · [`rfcs/`](./rfcs/) · [`ECOSYSTEM.md`](./ECOSYSTEM.md) | オープンRFC審査、コミュニティ編集可能ロードマップ、認定外部ワールドパック登録 | メンテナー・ワールド創設者 |

---

## 📚 6大設計＆エンジニアリング聖典（Core Bibles）

- **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** — エンジンとワールドパックの4層境界、`1 unit = 1 meter` 厳格スケール、IPファイアウォール規定
- **[`kernel/KERNEL_SPEC.md`](./kernel/KERNEL_SPEC.md)** — 自律世界カーネル、狩り疲労防止、経済シンク、感覚安全規格
- **[`nexus/NEXUS_PROTOCOL.md`](./nexus/NEXUS_PROTOCOL.md)** — Seed Nexus クロスワールド・アバターコンバート仕様
- **[`systems/CORE_MECHANICS_SPEC.md`](./systems/CORE_MECHANICS_SPEC.md)** — EXP/HP/DEF計算式、アクションフレーム、パリィ・スイッチ、5階層NPC分類
- **[`ROADMAP.md`](./ROADMAP.md)** — 4段階ロードマップ（**誰でもPRで提案・追記可能！**）
- **[`AI_COLLABORATION.md`](./AI_COLLABORATION.md)** — 人間主導キュレーションと品質を守る4つのレッドライン

---

## 🏅 コントリビューター表彰＆動的SVGパスポート

コアPRのマージや認定ワールドパックの登録で、[`ARCHITECTS_OF_THE_SEED.md`](./ARCHITECTS_OF_THE_SEED.md) に名前が永久に刻まれ、GitHubプロフィールに貼れる **Seed Nexus 建築家SVGパスポート**（[`docs/REWARDS.md`](./docs/REWARDS.md)）がもらえます：

<p align="center">
  <a href="./ARCHITECTS_OF_THE_SEED.md">
    <img src="./docs/cards/waterdolphinkiller.svg" alt="Seed Nexus Architect Passport Card" width="620" />
  </a>
</p>

---

## ⚡ 5分クイックスタート

```bash
git clone https://github.com/waterdolphinkiller/the-seed.git
cd the-seed

# 0. PyYAML をインストール（Seed Nexus の変換プロファイルと SDK が YAML の読み込みに使用）
python -m pip install pyyaml

# 1. コア構成・システム仕様・全11種テンプレートを検証
python scripts/validate_world.py

# 2. Seed Nexus コンバート自己テストを実行
python scripts/nexus_convert.py --test

# 3. 異ジャンル間アバター変換デモを実行
python scripts/nexus_convert.py --demo

# 4. 建築家SVGパスポートを再生成
python scripts/generate_nexus_card.py

# 5. Python SDK（Python 3.11+）と MCP サーバー
sdk/python/dev-install.sh
seed audit kernel/runtime/examples/mistweir --strict
seed-mcp --root kernel/runtime/examples/mistweir
```

参加したい方は **[`CONTRIBUTING.md`](./CONTRIBUTING.md)**、RFC は [`rfcs/0000-template.md`](./rfcs/0000-template.md)、ワールド登録は **[`ECOSYSTEM.md`](./ECOSYSTEM.md)** へ。

---

## 🌍 認定エコシステム・ワールド（Powered by The Seed）

外部ワールドパックはそれぞれ独立したコミュニティリポジトリで運営されています：

| ID | 外部コミュニティリポジトリ | ジャンル | 状態 |
| :--- | :--- | :--- | :--- |
| **World-Pack #001** | [`waterdolphinkiller/sao-100-floors`](https://github.com/waterdolphinkiller/sao-100-floors) | 非商用・100層浮遊城アクションRPG共創ワールド（28層以上点灯・ブラウザ3Dデモ稼働中） | 🟢 稼働中 |
| **World-Pack #002** | [`kttcat/ProjectGO`](https://github.com/kttcat/ProjectGO)（Townplace） | アーバンファンタジー群島・ソーシャルクラフト集落 | 🟢 稼働中 |
| **World-Pack #003+** | *あなたの世界をここに！* | ファンタジー / SF / オリジナル冒険世界 | 🌱 [`ECOSYSTEM.md`](./ECOSYSTEM.md) へPR登録 |

---

## ⚖️ デュアルライセンスと厳格なIP分離

- **エンジンコード・プロトコル・スキーマ・スクリプト**（`kernel/`、`nexus/`、`engine/`、`scripts/`）：**[MIT License](./LICENSE)**
- **システム設計書および11種テンプレート**（`systems/`、`templates/`、`docs/`）：**CC BY-SA 4.0**
- **IPファイアウォール**：`The Seed` のコアはオリジナルかつ商標フリーです。外部ワールドパックの内容と権利管理は、各リポジトリのメンテナーが責任を負います。
