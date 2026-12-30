# The Seed — Open-Source Virtual World Kernel

> A free, trademark-free open-source virtual world kernel separating reusable core engine specs, a 11-package Python SDK (`theseed`), MCP/Docker tooling, Web3D PBR runtime, and Seed Nexus cross-world conversion from independent community World-Packs.

- **Website**: https://waterdolphinkiller.github.io/the-seed/en/
- **Repository**: https://github.com/waterdolphinkiller/the-seed
- **License**: MIT (code, SDK, server, schemas, scripts, tests); CC BY-SA 4.0 additionally available for `templates/`, `kernel/*.md`, `nexus/*.md`
- **Snapshot**: `0ce1940` (2026-12-28) · 1 stars · 11 SDK packages · 2 ecosystem worlds

## Core Technologies
1. **11-Package Python SDK (`theseed`)**: Python 3.11+, stdlib + PyYAML + markdown-it-py only, descriptor-pinned anti-symlink I/O (`O_NOFOLLOW` / Windows handle pinning), strict anti-duplicate-key JSON decoder, enforced invariants (`sdk/python/INVARIANTS.md`).
2. **MCP & Docker Server**: Offline `seed-mcp` JSON-RPC 2.0 stdio server with read-only/validation tools (`scaffold_zone` only returns content; `validate_zone_files` verifies in an ephemeral scratch dir — the server never writes to pack files, and the agent writes after passing), plus `seed-server` MCP over HTTP Docker image (`server/run_linux.sh`, `run_mac.sh`, `run_windows.ps1`).
   - The player API of a shared world (`/play/v1`, served by `seed-server`, off by default), the GM console [`server/gm-console`](https://github.com/waterdolphinkiller/the-seed/tree/main/server/gm-console), the web text client [`clients/web`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/web), and for 3D scenes the bridge [`clients/bridge3d`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/bridge3d) and the shell page [`clients/shell`](https://github.com/waterdolphinkiller/the-seed/tree/main/clients/shell).
3. **Web3D PBR Runtime**: Meshopt `.glb` loader with real-time GPU 9-bone procedural auto-skinning, world-space anti-tiling weathering + contact AO shaders, 0%-idle-CPU optical shatter VFX, and zero-dependency Five-Sense Full-Dive login overlay (`engine/web3d/dive-login.js`).
4. **Five-Sense Physics Bus & Combat**: `sensory-bus.schema.yaml` (sight, hearing, touch/thermoception, smell, taste), `180–450 ms` telegraphed action combat frames, Just Parry, Switch relay.
5. **Seed Nexus Protocol v1.0**: Cross-world avatar conversion with `0–1000` proficiency scaling, currency/artifact vaulting, and SHA-256 `integrity_hash` verification.
6. **IP Firewall & Multi-OS CI**: Automated trademark scan across 9 core directories + Linux/macOS/Windows CI matrix.

## Open RFCs
- [PR #14: feat: 共用世界、玩家 API、網頁客戶端與 GM 後台（0.2.0）](https://github.com/waterdolphinkiller/the-seed/pull/14)
- [PR #13: fix(session): 強化敘事一致性、事實延續與選項差異](https://github.com/waterdolphinkiller/the-seed/pull/13)
- [PR #6: RFC-0001｜角色骨架與動畫格式（Humanoid / VRMA）](https://github.com/waterdolphinkiller/the-seed/pull/6)

## Recent Commits
- `0ce1940` (2026-12-28) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `538286f` (2026-12-27) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `11444f6` (2026-12-26) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `2e53632` (2026-12-25) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
- `f5f8396` (2026-12-24) chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]
