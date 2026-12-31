# 🌍 The Seed Ecosystem — Community Worlds Registry

**The Seed** is a standalone, trademark-free open-source virtual world engine. Independent communities and creators fork or adopt The Seed's schemas, 3D runtime, and governance to build completely separate virtual worlds — each hosted in its own repository under its own community stewardship.

---

## 🪐 Registered Community Worlds

| # | World Name | Topology | Ruleset | Repository / Live Demo |
| :---: | :--- | :--- | :--- | :--- |
| **#001** | **Floating 100-Floor Steel Tower (Fan World Pack)** | 100-Floor Vertical Tower | Zero-Magic Sword Skills + 5-Sense Physical Specs + Browser 3D | External Community World: [`waterdolphinkiller/sao-100-floors`](https://github.com/waterdolphinkiller/sao-100-floors) · [Live 3D Observatory](https://waterdolphinkiller.github.io/sao-100-floors/) |
| **#002** | **Townplace（都市奇幻 Urban Fantasy）** | Archipelago（Townplace 主島＋神道島，尖沙咀示範城市） | Urban Fantasy 都市奇幻 · Social Crafting Settlement + Forkable City Base · Zero-Magic, No-Punishment Failure | [`kttcat/ProjectGO`](https://github.com/kttcat/ProjectGO) · [Townplace](https://kttcat.github.io/ProjectGO/townplace/) · [TST Demo](https://kttcat.github.io/ProjectGO/tst/) |

---

## 🌱 Plant Your Own World on The Seed!

Want to build an original 100-floor cultivation tower, a subterranean abyss, a floating sky-archipelago, a cyberpunk orbital city, or a fantasy guild continent?

1. **Fork** [`waterdolphinkiller/the-seed`](https://github.com/waterdolphinkiller/the-seed) (or copy [`templates/world-pack.yaml`](./templates/world-pack.yaml) into a brand-new repository).
2. Configure your ruleset (`magic_system`, `combat_model`, `topology`) and build your first zone using [`templates/`](./templates/).
3. From a **The Seed checkout** (your fork or a separate copy), use Python 3.11+ to check your world. Replace `../my-world` with the directory containing your `world-pack.yaml` and `zones/`:
   ```sh
   python -m pip install pyyaml "markdown-it-py>=4.3,<5"
   python kernel/runtime/seed_runtime.py --audit ../my-world --strict
   ```
   `python scripts/validate_world.py` checks the core checkout, not your world.
4. Submit a 1-line PR adding your world to the table above so players across The Seed Nexus can discover your sky!

> **Legal Separation Notice:** Each external world listed above is independently authored, governed, and maintained by its own community. **The Seed** core repository contains zero third-party trademarks or copyrighted world content.
