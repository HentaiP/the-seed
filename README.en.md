# 🌱 The Seed — Open-Source Virtual World Kernel

<p align="center">
  <a href="./README.md">繁體中文</a> |
  <strong>English</strong> |
  <a href="./README.ja.md">🇯🇵 日本語</a>
  &nbsp;·&nbsp;
  <a href="https://waterdolphinkiller.github.io/the-seed/en/">🌐 Website</a>
  &nbsp;·&nbsp;
  <a href="./ARCHITECTURE.md">📐 Architecture</a>
  &nbsp;·&nbsp;
  <a href="./ROADMAP.md">🗺️ Open Roadmap</a>
  &nbsp;·&nbsp;
  <a href="./systems/CORE_MECHANICS_SPEC.md">⚙️ Core Mechanics</a>
  &nbsp;·&nbsp;
  <a href="./nexus/NEXUS_PROTOCOL.md">🌐 Seed Nexus</a>
  &nbsp;·&nbsp;
  <a href="./docs/REWARDS.md">🏅 Architect Passports</a>
  &nbsp;·&nbsp;
  <a href="./ECOSYSTEM.md">🌍 Ecosystem</a>
  &nbsp;·&nbsp;
  <a href="https://discord.gg/B5aDevWKFs">💬 Discord Community</a>
</p>

<p align="center">
  <a href="https://discord.gg/B5aDevWKFs"><img src="https://img.shields.io/badge/Discord-Join%20Community-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join Official Discord" /></a>
  <img src="https://img.shields.io/badge/License-MIT%20%2F%20CC%20BY--SA%204.0-2EE6A6?style=for-the-badge" alt="Dual License" />
  <img src="https://img.shields.io/badge/IP%20Firewall-100%25%20Trademark--Free-F5C451?style=for-the-badge" alt="100% Trademark-Free" />
  <img src="https://img.shields.io/badge/Runtime-Web3D%20PBR%20%2F%20Seed%20Nexus%20v1.0-3FE0FF?style=for-the-badge" alt="Web3D PBR & Seed Nexus" />
  <img src="https://img.shields.io/badge/Governance-Open%20RFC%20%26%20Community%20Roadmap-A76BFF?style=for-the-badge" alt="Open RFC Governance" />
</p>

> *"A free, open-source virtual world seed — empowering anyone to plant their own multi-tier citadel, seamless fantasy continent, or sci-fi frontier while letting player avatars travel across connected worlds."*

---

## 🧭 Vision: Why `The Seed` Exists

Virtual-world projects usually stall on one of two things: every team rebuilds the same core mechanics and 3D tooling, or the engine gets tangled up with someone else's IP.

`The Seed` splits the job in two: a **core engine** and **independent world packs** (World-Packs):

1. **A trademark-free core**: this repository holds only original specifications, math, cross-world conversion protocols, Web3D PBR modules and 11 templates (10 core templates + the `persona.md` narrative companion) — no third-party trademarks or copyrighted lore.
2. **Fork and start**: drop a `world-pack.yaml` into any repo and grow your own tower RPG, fantasy realm, sci-fi arena or social hub.
3. **Connected worlds (Seed Nexus)**: any two worlds that follow the protocol let a player's avatar travel between them as a signed JSON packet, carrying its identity, appearance, titles and skill proficiencies (converted by the target world's profile; currency and world-exclusive items stay home).

---

## 🧩 Eight Core Modules & Division of Labor

| Module | Directory / Entrypoint | Scope | Ideal Contributors |
| :--- | :--- | :--- | :--- |
| **1. Autonomous World Kernel** | [`kernel/`](./kernel/) · [`systems/kernel/`](./systems/kernel/README.md) | Dual-process ecology balancing, sensory safety bus (zero-pain cap, accessibility, instant logout), safe zones | Systems & backend architects |
| **2. Seed Nexus Protocol** | [`nexus/`](./nexus/) · [`scripts/nexus_convert.py`](./scripts/nexus_convert.py) | Cross-world avatar conversion schema, proficiency weight mapping, genre-safe inventory vaulting CLI | Protocol & Python/Rust engineers |
| **3. Universal RPG Systems** | [`systems/`](./systems/) · [`progression-curve.yaml`](./systems/progression-curve.yaml) | Lv.1–100 curves, telegraphed action combat frames, Just Parry, Switch/Relay, multi-bar bosses, guilds | Game designers & combat programmers |
| **4. Web3D PBR Runtime** | [`engine/web3d/`](./engine/web3d/) · [`docs/techniques/`](./docs/techniques/web3d-world-pack-techniques.md) | Humanoid auto-rig loader, world-space PBR weathering shader, blade trails, digital dissolution VFX & Web3D perf/env notes | Three.js / WebGPU / GLSL engineers |
| **5. 10 Core + 1 Companion Templates** | [`templates/`](./templates/) · [`templates/README.md`](./templates/README.md) | 10 core templates (`world-pack`, zone, environment, boss, skill, item, quest, NPC card, guild, spatial audio) + `persona.md` narrative companion | Worldbuilders & technical writers |
| **6. Validation & Honor Tooling** | [`scripts/`](./scripts/) · [`.github/workflows/`](./.github/workflows/validate.yml) | Schema/world-pack validator, unit tests, automated SVG Architect Passport generator | DevOps & tooling contributors |
| **7. Open Governance & Ecosystem** | [`GOVERNANCE.md`](./GOVERNANCE.md) · [`rfcs/`](./rfcs/) · [`ECOSYSTEM.md`](./ECOSYSTEM.md) | Open RFC review, community-editable roadmap, certified external World-Pack registry | Maintainers & World-Pack Founders |
| **8. Python SDK, Server, Clients & Agent Skill** | [`sdk/python/`](./sdk/python/) · [`server/`](./server/README.md) · [`server/gm-console/`](./server/gm-console/README.md) · [`clients/web/`](./clients/web/README.md) · [`clients/bridge3d/`](./clients/bridge3d/README.md) · [`clients/shell/`](./clients/shell/README.md) · [`docs/MCP.md`](./docs/MCP.md) · [`kernel/skills/the-seed-kernel/`](./kernel/skills/the-seed-kernel/SKILL.md) | 11 `theseed` packages (Python 3.11+), `seed` / `seed-mcp` CLI, server (MCP over HTTP, the player API of a shared world, Docker image), GM console, web text client, bridge & shell page for 3D scenes, AI agent kernel skill | Python / MCP / backend & frontend engineers |

---

## 📚 Core Engineering & Design Bibles

| Document | Purpose |
| :--- | :--- |
| **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** | 4-layer Engine vs. World-Pack boundary, strict `1 unit = 1 meter` scale, and IP firewall rules |
| **[`kernel/KERNEL_SPEC.md`](./kernel/KERNEL_SPEC.md)** | Autonomous dual-process world management, anti-farm fatigue, and sensory safety invariants |
| **[`nexus/NEXUS_PROTOCOL.md`](./nexus/NEXUS_PROTOCOL.md)** | Cross-world character conversion specification & proficiency mapping rules |
| **[`systems/CORE_MECHANICS_SPEC.md`](./systems/CORE_MECHANICS_SPEC.md)** | Formulas for EXP/HP/DEF, telegraphed combat frames, Just Parry, Switch, and 5-tier NPC taxonomy |
| **[`ROADMAP.md`](./ROADMAP.md)** | 4-phase open evolution roadmap (**open for community PR edits!**) |
| **[`AI_COLLABORATION.md`](./AI_COLLABORATION.md)** | Human-curated quality bar and 4 strict anti-slop red lines |

---

## 🏅 Contributor Recognition & Live SVG Passports

A merged core PR or certified external World-Pack gets your name written into **[`ARCHITECTS_OF_THE_SEED.md`](./ARCHITECTS_OF_THE_SEED.md)** for good, plus an embeddable **Seed Nexus Architect Passport SVG** (`GENESIS`, `KERNEL_MASTER`, `WORLD_FOUNDER`, `SEED_BUILDER` — see [`docs/REWARDS.md`](./docs/REWARDS.md)):

<p align="center">
  <a href="./ARCHITECTS_OF_THE_SEED.md">
    <img src="./docs/cards/waterdolphinkiller.svg" alt="Seed Nexus Architect Passport Card" width="620" />
  </a>
</p>

---

## ⚡ 5-Minute Quickstart

```bash
git clone https://github.com/waterdolphinkiller/the-seed.git
cd the-seed

# 0. Install PyYAML (reads the YAML) and markdown-it-py (reads the README of a zone); the rest is the standard library
python -m pip install pyyaml "markdown-it-py>=4.3,<5"

# 1. Validate core architecture, systems specs, and all 10 core templates
python scripts/validate_world.py

# 2. Run Seed Nexus cross-world conversion self-tests
python scripts/nexus_convert.py --test

# 3. Preview a cross-genre avatar conversion demo
python scripts/nexus_convert.py --demo

# 4. Generate Seed Nexus Architect Passport SVG cards
python scripts/generate_nexus_card.py

# 5. Python SDK (Python 3.11+) and MCP server (Windows: sdk\python\dev-install.ps1)
sdk/python/dev-install.sh
seed audit kernel/runtime/examples/mistweir --strict
seed-mcp --root kernel/runtime/examples/mistweir
```

SDK docs: [`sdk/python/README.md`](./sdk/python/README.md) · invariants: [`sdk/python/INVARIANTS.md`](./sdk/python/INVARIANTS.md) · MCP: [`docs/MCP.md`](./docs/MCP.md) · AI agent skill: [`kernel/skills/the-seed-kernel/SKILL.md`](./kernel/skills/the-seed-kernel/SKILL.md) · Docker server (`server/run_linux.sh`, `run_mac.sh`, `run_windows.ps1`): [`server/README.md`](./server/README.md) · Web3D perf/env notes: [`docs/techniques/web3d-world-pack-techniques.md`](./docs/techniques/web3d-world-pack-techniques.md).

A shared world for many players: with the player API of the same server on (`/play/v1`, off by default), people play in the [web text client](./clients/web/README.md) or the [shell page for 3D scenes](./clients/shell/README.md), and whoever runs it sees health, usage and records in the [GM console](./server/gm-console/README.md).

Want to contribute? Read **[`CONTRIBUTING.md`](./CONTRIBUTING.md)**, open an RFC via [`rfcs/0000-template.md`](./rfcs/0000-template.md), or register your World-Pack in **[`ECOSYSTEM.md`](./ECOSYSTEM.md)**.

---

## 🌍 Ecosystem Worlds (Powered by The Seed)

External World-Packs live in independent community repositories:

| ID | External Community Repository | Genre | Status |
| :--- | :--- | :--- | :--- |
| **World-Pack #001** | [`waterdolphinkiller/sao-100-floors`](https://github.com/waterdolphinkiller/sao-100-floors) | Non-commercial 100-floor floating citadel co-creation RPG (28+ floors illuminated + live browser 3D demos) | 🟢 Active |
| **World-Pack #002** | [`kttcat/ProjectGO`](https://github.com/kttcat/ProjectGO) (Townplace) | Urban Fantasy archipelago · social-crafting settlement | 🟢 Active |
| **World-Pack #003+** | *Plant your own world!* | Fantasy / Sci-Fi / Cultivation / Original | 🌱 Register via PR to [`ECOSYSTEM.md`](./ECOSYSTEM.md) |

---

## ⚖️ Dual License & IP Firewall

- **Engine code, protocols, schemas, SDK, server, clients, scripts, and tests** (`kernel/`, `nexus/`, `engine/`, `scripts/`, `sdk/`, `server/`, `clients/`, `tests/`): **[MIT License](./LICENSE)** (all 13 `pyproject.toml` files in `sdk/python/`, `server/seed-server/` and `server/gm-console/` declare `license = "MIT"`).
- **Worldbuilding templates & spec docs** (`templates/`, `kernel/*.md`, `nexus/*.md`): additionally available under **CC BY-SA 4.0** per [`LICENSE`](./LICENSE).
- **IP firewall**: the `The Seed` core is original and trademark-free. Each external World-Pack's maintainers are responsible for their own content licensing.
