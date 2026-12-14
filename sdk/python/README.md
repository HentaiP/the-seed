# The Seed SDK（Python）

`kernel/runtime/` 與 `scripts/` 的參考實作，拆成十一個各自獨立的套件（distribution），共用 `theseed` 命名空間（PEP 420：`src/theseed/` 底下沒有 `__init__.py`）。只依賴標準函式庫與 PyYAML，需要 Python 3.11+。全部套件同一個版號（現在是 `0.1.0`）。

| 套件 | 模組 | 負責 |
| :--- | :--- | :--- |
| `theseed-core` | `theseed.core` | 共用型別（`Phase`、`Npc`、`Quest`、`Persona`、`Zone`）、錯誤型別、驗證預算（`ValidationLimits`）、文字安全（`visible_form`、`display_text`、`report_text`、`safe_line`、`dump_json`）、ID 規則、引擎請求的段落標記。不做任何 IO |
| `theseed-fs` | `theseed.fs` | 唯一會開檔的地方：`PackRoot`（根目錄只開一次，之後的讀檔、列目錄與檢查都從那個描述符逐層以 `O_NOFOLLOW` 往下走）、`Scratch`（私有暫存目錄）、報告的原子替換寫入、`backend_name()`（`posix` 或 `fallback`；`windows` 只有介面） |
| `theseed-pack` | `theseed.pack` | 世界包：受限的 YAML 載入器、各格式的解析、跨檔案分析、`load_zone`／`validate_zone`／`audit` |
| `theseed-world` | `theseed.world` | 世界狀態：時鐘與週期、氣溫、天氣（同一個 seed 得到同樣的天氣）、旗標規則、登場、作息、地點 |
| `theseed-llm` | `theseed.llm` | 模型能力契約：`TextGeneration`、`OpenAICompatible`（任何 OpenAI 相容的 `/chat/completions` 端點）、`UnconfiguredText` |
| `theseed-memory` | `theseed.memory` | NPC 記憶（保留，尚未實作） |
| `theseed-session` | `theseed.session` | 回合引擎：規劃者 → 守門 → 敘事者 → 守門 → 提交；`Session.act()` 回傳 `TurnResult`，`Session.preview()` 回傳一回合會送出的請求 |
| `theseed-probe` | `theseed.probe` | 知識邊界抽樣檢查 |
| `theseed-nexus` | `theseed.nexus` | Seed Nexus 跨世界化身轉換 |
| `theseed-mcp` | `theseed.mcp` | MCP：`theseed.mcp.tools`（工具本身，不含傳輸層）與 `theseed.mcp.stdio`（JSON-RPC 與行程訊號） |
| `the-seed` | `theseed.cli` | 總包：以 `==` 依賴以上全部，提供 `seed` 與 `seed-mcp` 指令 |

依賴只能單向，`tests/test_import_direction.py` 逐一檢查每個模組的 import、`core` 不做 IO、描述符相關呼叫只在 `theseed.fs`、各 `pyproject.toml` 宣告的依賴：

```
core ◄── fs ◄── pack ◄── world ◄── session ◄── probe
  ▲                 ▲                 ▲  ▲
  ├── llm ──────────┼─────────────────┘  │
  ├── memory ──(fs)─┼────────────────────┘
  ├── nexus         │
  └── mcp ──────────┴── (pack, nexus)
the-seed（cli）→ 全部
```

## 用法

```python
from theseed.fs import PackRoot
from theseed.pack import audit, load_zone
from theseed.session import Session
from theseed.world import World

with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    zone = load_zone(root, "zones/zone-001")       # 不合格就丟 PackError（含全部錯誤）
    print(audit(root, strict=True).text)

session = Session(World(zone, seed=0), text_model)   # text_model：OpenAICompatible(base_url, model) 或任何 TextGeneration
result = session.act("我走到燈守塔下。")              # result.status、result.text、result.flags_set、result.notes
```

```bash
seed validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
seed audit kernel/runtime/examples/mistweir --strict
seed preview kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
seed play <zone> --pack-root <pack> --base-url <url> --model <name>      # 金鑰只從 SEED_LLM_API_KEY 讀
seed probe <zone> --pack-root <pack> --dry-run
seed nexus --test
seed-mcp --root kernel/runtime/examples/mistweir
```

每個 `seed` 子指令跑的都是它所取代的舊入口的同一段程式，輸出相同（`tests/test_cli.py` 逐位元組比對）。不安裝也能用：舊的入口（`kernel/runtime/seed_runtime.py`、`kernel/runtime/boundary_probe.py`、`scripts/seed_mcp.py`、`scripts/nexus_convert.py`）會自己把 `sdk/python/*/src` 加進 `sys.path`，參數與輸出照舊，也照舊提供原本的名稱給 import 它們的程式。

## 開發

```bash
python3 -m venv .venv && . .venv/bin/activate
sdk/python/dev-install.sh                    # 依相依順序以 editable 模式裝全部（Windows：sdk\python\dev-install.ps1）
sdk/python/check_install.sh python3          # 兩個全新的 venv：editable 逐一安裝，以及從本機 wheel 一般安裝總包

python sdk/python/tests/test_import_direction.py
python sdk/python/tests/test_fs.py           # 以及 test_pack.py、test_llm.py、test_session.py、test_cli.py
python tests/golden/run_golden.py            # 黃金回合：mistweir 的腳本化回合，逐欄比對 tests/golden/mistweir/*.json
```
