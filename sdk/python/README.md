# The Seed SDK（Python）

`kernel/runtime/` 與 `scripts/` 的參考實作，拆成十一個各自獨立的套件（distribution），共用 `theseed` 命名空間（PEP 420：`src/theseed/` 底下沒有 `__init__.py`）。只依賴標準函式庫、PyYAML 與 markdown-it-py（授權見 [`THIRD_PARTY.md`](../../THIRD_PARTY.md)），需要 Python 3.11+；唯一的選用依賴是 `theseed-nexus[sign]`（`cryptography`，Seed Nexus 的簽章與驗章，沒裝時這些路徑一律失敗並說明；Intel 的 Mac 請裝 `"cryptography<49"`，49 起沒有給它的現成版本，`pip` 會改成下載編譯工具自己編）。全部套件同一個版號（現在是 `0.2.0`）。

給 AI 代理（與人）的完整操作說明在 [`kernel/skills/the-seed-kernel/SKILL.md`](../../kernel/skills/the-seed-kernel/SKILL.md)（世界包格式、驗證訊息、回合引擎、模型設定、記憶與存檔、MCP、伺服器、貢獻規則；`tests/test_skill_docs.py` 對照程式檢查它）。

**目錄**

- [套件與模組](#套件與模組)
- [依賴方向](#依賴方向)
- [用法](#用法)
  - [記憶與存檔](#記憶與存檔)
  - [命令列](#命令列)
  - [請求標頭](#請求標頭)
  - [決策與向量模型](#決策與向量模型)
- [從 0.1.0 升級](#從-010-升級)
- [開發](#開發)

## 套件與模組

| 套件 | 模組 | 負責 |
| :--- | :--- | :--- |
| `theseed-core` | `theseed.core` | 共用型別（`Phase`、`Npc`、`Quest`、`Persona`、`Zone`）、錯誤型別、驗證預算（`ValidationLimits`）、文字安全（`visible_form`、`display_text`、`report_text`、`safe_line`、`dump_json`）、ID 規則、引擎請求的段落標記。不做任何 IO |
| `theseed-fs` | `theseed.fs` | 唯一會開檔的地方：`PackRoot`（根目錄只開一次，之後的讀檔、列目錄與檢查都從那個描述符逐層以 `O_NOFOLLOW` 往下走；`record_reads()` 記下讀過的每個檔案的 SHA-256）、`SaveRoot`（唯一可寫的根目錄：存檔，同樣釘住描述符，目錄 0700、檔案 0600，原子替換與附加寫入，拒符號連結與特殊檔；`mkdir` 獨佔建立新目錄、`publish` 獨佔建立新檔（名稱已被占用就失敗，連結也算占用），`read_private` 只在檔案與其目錄都只屬於目前使用者時才讀）、`Scratch`（私有暫存目錄）、報告的原子替換寫入、`read_named`（命令列上指名的檔案：有上限、只收一般檔案、不會卡在 FIFO）、`backend_name()`（`posix`；`windows`：根目錄以 handle 開啟一次，其下每一層都相對於上一層的 handle 開啟，任何 reparse point 一律拒收，名稱照 Windows 的規則檢查，建立的目錄與檔案只給目前使用者權限，`theseed/fs/_windows.py` 開頭寫明它留下的缺口；兩者都沒有的平台是 `fallback`） |
| `theseed-pack` | `theseed.pack` | 世界包：受限的 YAML 載入器、各格式的解析、跨檔案分析（`shared_flags` 與 `<zone_id>/<flag>` 跨區引用也在此檢查）、`load_zone`／`validate_zone`／`audit` |
| `theseed-world` | `theseed.world` | 世界狀態：時鐘與週期、氣溫、天氣（同一個 seed 得到同樣的天氣）、旗標規則（含跨區的共用旗標與 RFC-0003 的 `scope`：`rule_scope()`）、登場、作息、地點；`snapshot()`／`restore()`（存檔與黃金測試用，只存引擎決定的東西，其餘都由它推得）；`zones_of_pack()` 載入整包每一區（共用世界用） |
| `theseed-llm` | `theseed.llm` | 模型能力契約，五種：`TextGeneration`、`Decision`（引擎列出候選的題目，答案不在候選內就是 error，狀態與題目合計 24 KB 上限；`score` 的候選是依序由低到高的等級，寫成 `[鍵, 說明]` 的有序清單，或依插入順序的物件）、`Embedding`、`Speech`／`CloneSpeech`、`Transcription`；每種都有 `Unconfigured*`（沒接就關掉該功能）與 `Fake*`（腳本化、可重現）；OpenAI 相容的 adapter（`OpenAICompatible`、`OpenAIEmbedding`、`OpenAISpeech`、`OpenAITranscription`）、`TextBackedDecision`、`DecisionHTTP`（`POST <base>/decide` 的介面）、`TypedQuestionsHTTP`（型別化問題的決策服務，送到設定的完整 URL）全部走同一個 HTTP client（`Endpoint`）；`ModelSet` 一次帶齊五種，可由設定檔建立 |
| `theseed-memory` | `theseed.memory` | NPC 記憶：事件（來源封閉集合：親眼所見〔只有引擎確認的事〕、敘事〔模型寫的場面，重要度最多 4，永不成為核心事實〕、有人說過、推論、作者設定；選填的 `audience`：`world` 或 `player:<id>`，共用世界的召回與核心印象只取讀得到的，而且每位 NPC 依 audience 分組存放：`world/` 一組、`players/<玩家>/` 每位玩家一組，各有事件帳、核心印象、整理紀錄與上限）、召回（關鍵字 BM25 × 世界時間衰減 × 重要度；選填的向量與決策篩選）、日終整理（規則版；模型版只有介面）、Tier 政策；`InMemoryStore` 與 `SqliteStore`（存檔裡每位 NPC 一個目錄，VENDOR 的放在它的區域底下 `memory/zones/<zone_id>/<npc_id>/`，換個區域重開存檔也不會讀到別區的同名 NPC；每位 NPC 的事件編號來自它自己的計數檔 `next_id`，絕不從文字推算；`events.jsonl` 是唯一的依據；搜尋索引不在存檔裡，由帳本在記憶體中建出；每位 NPC 的變更都在它的鎖底下進行） |
| `theseed-session` | `theseed.session` | 回合引擎：規劃者 → 守門 → 敘事者 → 守門 → 提交；`Session.act()` 回傳 `TurnResult`（含 `world_snapshot`），`Session.preview()` 回傳一回合請求的預覽（不呼叫模型，與實際送出的差在哪裡見下）；給了記憶庫就記錄、召回、日終整理（規劃者從不看記憶，只指出玩家要誰回想，記憶出錯不擋回合）；`theseed.session.save` 是存檔格式 v2（`index.json` 加每區一檔：多區、共用旗標；讀得懂 v1，第一次寫回時備份成 `world.v1.json`）；`theseed.session.shared` 是多人共用世界（RFC-0003：世界層／玩家層、每區一條佇列、提交時重新驗證、`world-save/v1`＋`player-save/v1`、單人存檔匯入） |
| `theseed-probe` | `theseed.probe` | 知識邊界抽樣檢查 |
| `theseed-nexus` | `theseed.nexus` | Seed Nexus 跨世界角色交換（[`nexus/NEXUS_PROTOCOL.md`](../../nexus/NEXUS_PROTOCOL.md)）：轉換設定是資料（`seed/profiles/`，套件內附複本；`ProfileCatalog`、`audit_problem` 供稽核用）、簽章的 v2 封包（`export_avatar`、`verify_packet`、`import_avatar`；ed25519 信任清單、目標世界綁定與必填效期、匯入紀錄防重放、只還原最新一份的原世界快照並帶回在外的進步，兩個世界互相宣告夥伴時也帶回新技能；快照屬於封存它的部署；不能還原的回家封包預設拒絕（`home_not_restorable`，可明確改當訪客；那份副本帶 `imported_as_visitor` 標記，再匯出時不會封新快照）；只有封存快照的部署能還原（每次匯入都要給本部署的 `--deployment`）；換算後再也匯出不了的訪客在匯入時就拒絕（`unexportable`），回家的快照照常還原、只在報告的 `warnings` 提醒；原世界匯出後角色外出中，`is_away`；`release_avatar` 只撤銷本部署記下的事件；紀錄只保留每個角色最新的一筆，其餘移到封存檔）、舊版 v1 轉換器與它的輸入規則（`check_avatar`、`check_packet`、`convert_checked`，MCP 工具與命令列共用；v1 對照表照 main 原樣凍結，不讀設定檔） |
| `theseed-mcp` | `theseed.mcp` | MCP：`theseed.mcp.tools`（工具本身，不含傳輸層）與 `theseed.mcp.stdio`（JSON-RPC 與行程訊號） |
| `the-seed` | `theseed.cli` | 總包：以 `==` 依賴以上全部，提供 `seed` 與 `seed-mcp` 指令 |

**Windows 與 OneDrive：** `windows` 後端拒收一切 reparse point，沒有例外：符號連結、目錄連接點、OneDrive「隨選檔案」的佔位檔，以及重複資料刪除（Data Deduplication）留下的檔案都算在內。讀檔時無法確認這種項目的內容就在本機、而且就是看到的那一個，所以寧可拒收；錯誤會指出是哪個檔案（訊息寫的是 `symlinks are refused`，OneDrive 的佔位檔也是這一句）。因此世界包（以及 `--save`／`--memory` 的存檔目錄）請放在 OneDrive 管不到的地方，例如 `C:\seed\packs`，不要放在被 OneDrive 重新導向的「文件」「桌面」「圖片」底下。SDK 自己建立的目錄與檔案只給目前使用者權限（DACL），這一點維持不變。

## 依賴方向

依賴只能單向，`tests/test_import_direction.py` 逐一檢查：

- 每個模組的 import（相對 import 照 Python 的規則換算成它實際指到的套件，所以 `core` 裡的 `from ..session import x` 一樣會被抓到）。
- `core` 不做 IO。
- 開檔讀寫只在 `theseed.fs`（其他地方不呼叫內建的 `open()`，也不用路徑的 `open(模式)`、`read_text()`、`read_bytes()`、`write_text()`、`write_bytes()`；命令列上指名的檔案經 `theseed.fs.read_named` 讀，有上限、只收一般檔案、不會卡在 FIFO）。
- 描述符相關呼叫只在 `theseed.fs`。
- 各 `pyproject.toml` 宣告的依賴。

```text
core ◄── fs ◄── pack ◄── world ◄── session ◄── probe
  ▲                 ▲                 ▲  ▲
  ├── llm ──────────┼─────────────────┘  │
  ├── memory ──(fs)─┼────────────────────┘
  ├── nexus ──(pack)┤
  └── mcp ──────────┴── (pack, nexus)
the-seed（cli）→ 全部
```

`llm` 只用 `core`；`memory` 只用 `core` 與 `fs`（寫存檔要經過 `fs`），召回第二條路線用的向量與決策模型隨查詢傳進來，透過 Protocol 使用。

## 用法

```python
from theseed.fs import PackRoot
from theseed.pack import audit, load_zone
from theseed.session import Session
from theseed.world import World

with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    zone = load_zone(root, "zones/zone-001")       # 不合格就丟 PackError（含全部錯誤）
    print(audit(root, strict=True).text)

session = Session(World(zone, seed=0), None)       # 沒有模型也能看：這一回合會送出什麼，不連網
print(session.preview("我走到燈守塔下。"))
```

要真的玩，給它一個模型：任何有 `/chat/completions` 的端點都可以，用 `resolve_api_key()` 從環境變數 `SEED_LLM_API_KEY` 讀取金鑰，未設定時傳入 `None`。

```python
from theseed.llm import OpenAICompatible, resolve_api_key

base_url, model = "http://127.0.0.1:8000/v1", "text-model-a"            # 換成你的端點與模型名稱
text_model = OpenAICompatible(base_url, model, api_key=resolve_api_key())
session = Session(World(zone, seed=0), text_model)
result = session.act("我走到燈守塔下。")              # result.status、result.text、result.flags_set、result.notes、result.cause
```

作廢的回合不改變任何狀態，`result.cause` 說明原因：

- `"refused"` 是守門拒絕（旗標、登場、格式一直不對），玩家看到「本回合不符合世界規則，已作廢」。
- `"service"` 是最後一次嘗試連不上模型服務（HTTP 錯誤狀態、逾時、連線不能用），玩家看到「模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變」，換一個行動沒有用，稍後再試即可。
- `"closed"` 只有共用世界會有：回合途中世界被關閉（或需要重新開啟），玩家看到「世界已關閉，本回合沒有進行，世界狀態沒有改變」。

### 記憶與存檔

預設關閉，關閉時請求裡不帶任何記憶。

```python
from theseed.llm import ModelSet, OpenAICompatible, TextBackedDecision, resolve_api_key
from theseed.memory import SqliteStore
from theseed.session.save import SaveGame, pack_lock

with PackRoot.open("kernel/runtime/examples/mistweir") as root:
    reads = root.record_reads()                        # 存檔要記下讀了哪些檔案
    zone = load_zone(root, "zones/zone-001")

text = OpenAICompatible(base_url, model, api_key=resolve_api_key())
with SqliteStore("saves/one") as store:                # saves/one/memory/<npc_id>/：core.md、events.jsonl、…
    session = Session(World(zone), ModelSet(text=text, decision=TextBackedDecision(text)), memory=store)
    game = SaveGame(store.place)                       # 記憶與存檔是同一個目錄
    game.hold()                                        # 先取得存檔，再問有沒有存檔
    if game.exists():
        game.resume(session, pack_lock(reads))         # 有存檔：從磁碟接著玩
    else:
        game.start(session)                            # 沒有存檔：開始一份；兩者都沒做就 act() 會被拒絕（SessionHalted）
    session.act("我問燈守，燈籠線是哪裡被撞熄的。")      # 在場且會記憶的 NPC 記下這一回合；敘事者看得到他們召回的記憶
    game.write(session, pack_lock(reads))              # saves/one/index.json 與 zones/*.json
```

會留在磁碟的東西，只有持有那份存檔的工作階段能改：

- **先 `start` 或 `resume`，才能玩。** 用 `SqliteStore` 的工作階段在那之前 `act()` 會丟 `SessionHalted`。沒有記憶庫、或用 `InMemoryStore` 的可以先玩，要存時再對一個空目錄 `start`，玩過的內容都在。
- **已經有存檔的目錄只能 `resume`**，包括第一次進的新區。`write` 不會幫你認領存檔。
- **一份存檔同時只屬於一個工作階段**：最後一個 `resume` 它的那一個。被接手的停下來，要從磁碟 `resume`。
- **`SaveRoot`（或 `SqliteStore`）關閉就放開存檔。** 工作階段手上的內容與對話歷史都還在；在新開的目錄上 `SaveGame.reopen(session)` 就能接著玩，直接 `write` 也可以，條件是中間沒有別人改過。用 `SqliteStore` 時先把新開的記憶庫交給 `session.memory`。關閉前先存檔：還沒存的那幾回合會留在歷史裡，NPC 不會記得。
- **一個工作階段一輩子只屬於一份存檔。** 要換存檔欄位，就用新的 `Session` 對那個目錄 `resume` 或 `start`。
- **一個記憶庫物件一輩子只屬於一個工作階段（或一個共用世界）**，從交給它的那一刻起，`InMemoryStore` 與自製的也一樣。下一個要另開一個：同一個目錄再開一次 `SqliteStore(...)`。拿去給第二個會是 `MemoryRuleError`（共用世界是 `SharedWorldError`）。回合進行中不能換 `session.memory`。

`Session.standing()` 說明目前是哪一種狀態，`Session.halted` 說明為什麼不能玩、該做什麼。完整的表在 [INVARIANTS.md](INVARIANTS.md#who-may-change-a-save-and-when)。

誰會記憶由 persona 的 `tier` 決定：

- 沒有 persona 就是 AMBIENT（不記）。只有某一區放了某位 NPC 的 persona 時，他出現的每一區都用那個等級（`TierPolicy`，不分載入順序）：`seed play --memory` 為此會讀同一個世界包的其他區。別區的 persona 等級互相不同、或是 `VENDOR`（記憶屬於那一區）時，單機照常遊玩、他在這一區不記，並印一行警告；共用世界則拒絕開啟。
- VENDOR 只記在本區、區域重置就清空，不留核心印象（只有事件帳），存在 `memory/zones/<zone_id>/<npc_id>/`，所以區域沒寫 `zone_id`（`environment.yaml` 與 `README.md` 都沒有）時它不留任何記憶（每次讀寫都 `MemoryRuleError`，該回合只少這一位 NPC 的記憶並附註），絕不改存到同名夥伴用的 `memory/<npc_id>/`。`seed play` 與 `seed preview` 搭配 `--memory` 時會在啟動時提示。
- QUEST_GIVER 不另記。
- COMPANION 與 WORLD_UNIQUE 另有核心印象。

玩家的每一句輸入都照原話記成「有人說過」（`玩家說：「…」`），整理時永遠不會變成 NPC 認定的事實。

用唯讀的 `SaveGame(root, lock_save=False)` 讀出來的工作階段只供觀看，不能玩也不能存檔，要由可寫的 `SaveGame` 重新 `resume`。世界存檔是記憶的提交點：一份存檔只有一個提交點，就是它在所有區域提交過的回合數總和（單區存檔就是那一區的回合數），每筆事件帶著依同樣算法記下的回合（換到別區、或回到回合數較少的區域，都不會丟掉其他區已提交的記憶），讀檔續玩（`SaveGame.resume`／`Session.resume`）、開始一個還沒有索引的存檔（`SaveGame.start`，回到第 0 回合）或存檔寫入失敗（`SaveGame.write`）時，比存檔回合新的記憶都在各 NPC 的鎖內丟棄（取得存檔時一律先做，這次不開記憶或改用別的記憶庫也一樣）：

- 事件帳只留到存檔那一回合。
- 建立在被丟棄事件上的推論一起移除。
- 事件編號計數只增不減（不會重複發號）。
- 核心印象依剩下的事件帳用規則版重建，以那個存檔的 `elapsed_minutes`（`VENDOR` 是該區快照的 `minute`）為「現在」，丟掉的內容先備份到 `consolidation.md`。

一天結束後的記憶整理在下一個回合或 `/wait` 開始時才做，也就是結束那一天的回合存檔之後，所以整理不會把已提交的事件併進一個存檔可能失敗的回合。

存檔也記下最後處理過的一天（區域檔的 `consolidated_day`，讀進記憶體後是 `zones.<zone_id>.consolidated_day`，每區各自一個）：在結束一天的回合或 `/wait` 之後停下、再讀檔續玩，那一天一樣在下一個回合或 `/wait` 開始時整理，與沒有停下的遊戲完全相同（沒有這個欄位的舊存檔，把世界當下的那一天當作已處理）。

存檔格式 v2（`the-seed/save/v2`，RFC-0002 §2.6）讓一份存檔涵蓋一個世界包的多個區域，在磁碟上是索引加每區一檔：`index.json`（`schema`、`pack`、`current_zone`、`elapsed_minutes`、`shared_flags`、選用的 `bag`、`zones.<zone_id>.{file, sha256, turn}`）是唯一的提交點，每個區域存在 `zones/<隨機十六進位>.json`（`the-seed/zone-save/v1`：`zone_id` 與 v1 的內容 `pack`、`world`、`turn`、`consolidated_day`）。寫入時只把有變動的區域寫成新檔名的區域檔（一般回合只寫目前區域的區域檔與索引兩個檔），再以原子替換寫入索引，最後刪掉索引不再指向的區域檔；中途失敗時舊索引與它指向的檔都還在。讀取時只讀索引指向的檔並比對 `sha256`，不符就拒絕並指出區域；索引沒有指向的檔一律忽略，下次寫入時清掉。索引與每個區域檔各自的讀回上限預設 1 MiB（`SaveGame(root, max_bytes=...)`）。`SaveGame.read()` 回傳的仍是一個物件：`zones.<zone_id>` 各自保存 v1 的內容（`pack`、`world`、`turn`、`consolidated_day`），`current_zone` 記住上次所在的區域，`elapsed_minutes` 是這份存檔經過的遊玩分鐘數（每個提交的回合加上目前區域時鐘前進的分鐘、和那次提交一起寫入，只增不減；v1 遷移時等於那一區快照的 `minute`），`shared_flags` 列出已成立的共用旗標（`<owner 區>/<flag>`）。各區的 `pack` 鎖住該區讀到的所有檔案（含存檔當時的 `world-pack.yaml`），所以某一區的檔案改了只影響那一區的續玩，而在某一區接受了 `world-pack.yaml` 的變更之後，其他在舊版 manifest 下存檔的區域仍會要求確認；最上層的 `pack` 只鎖最後一次寫入時的 `world-pack.yaml`（鍵是載入時實際找到它的路徑：`--pack-root` 指向世界包本身時是 `world-pack.yaml`，指向上層目錄時是 `<目錄>/world-pack.yaml`），存檔裡還沒有快照的區域就以它比對（較早寫成、區域鎖不含 manifest 的存檔，第一次寫入改動最上層鎖之前，會把原本的 manifest 雜湊補進其他區的鎖，確認不會因此消失）。一份存檔只屬於一個世界：快照的 `world_id` 不同就拒絕續玩或寫入。`shared_flags` 在每一次恢復時依目前的世界包與 owner 區的快照重新計算（經過其他版本或 v1 存檔也一樣）：不再共用的移除、新宣告而 owner 區快照已成立的加入，逐一列出，下一次寫入寫回索引；世界包改版使存檔裡已成立的兩個旗標互斥時（全包互斥索引，跨區也算）拒絕任何一區的恢復並指出那一對，帶 `--accept-pack-change` 也一樣；沒有宣告 `zone_id` 的區域（鍵是 `""`）以區域檔鎖記下的區域目錄判斷屬於哪一區，屬於別區時拒絕恢復與寫入。同一份存檔同時只有一個寫入者：恢復（或開始新存檔）時取得存檔目錄的 `.lock`，持有到 `SaveRoot` 關閉，別的行程等不到鎖就 `SaveError`（存檔正在使用中）；索引替換報錯時讀回磁碟判斷是否已替換，無法判斷就丟 `SaveCommitUnknown`，`seed play` 不再接受回合，先重新讀取並驗證存檔、以讀到的那一份重建工作階段，讀不回就結束遊玩。記憶的時間基準：`COMPANION`、`WORLD_UNIQUE` 的跨區記憶用 `elapsed_minutes`（寫入、召回與整理的「現在」都是），`VENDOR` 仍用自己的區域時鐘。`world-pack.yaml` 可以選填 `shared_flags: {<flag>: {owner: <zone_id>}}`；共用旗標仍由 owner 區的任務宣告，只有 owner 區能讓它成立（其他區域提出時，`World.check_flags_detail` 回報 `owner_only`；`TurnResult.notes` 對非本區宣告或尚未公開的旗標一律只說「未宣告」，公開旗標才列名稱與原因）；旗標是單調的，一旦成立就不會撤回（沒有撤回的 API），其他區域的 `flag_rules` 與 NPC 的 `appears_when` 以 `<zone_id>/<flag>` 讀它（共用世界依旗標的作用域查世界層或本回合玩家的玩家層），`seed audit --strict` 會檢查區域存在、列在 `shared_flags`、owner 一致且 owner 區真的宣告了它。讀到 v1 存檔時在記憶體裡包成單區 v2（區域鍵是快照的 `zone_id`，沒有宣告 `zone_id` 的舊區域是 `""`，`seed play --save DIR` 不給區域時一樣找得到它；不給區域時只在存檔鎖住的那份 `world-pack.yaml` 所屬的世界包裡找 `current_zone`，`--pack-root` 指向包含好幾個世界包的上層目錄時，別的世界包裡同名的區域不算），第一次寫回存成索引加區域檔，原檔改名保留為 `world.v1.json`。開發中出現過的單檔 v2 `world.json` 也讀得懂，第一次寫回時轉成索引加區域檔，原檔保留為 `world.v2.json`。

`seed preview --memory` 顯示的就是續玩時會有的記憶（在記憶體裡算，不寫任何東西）。

#### 多人共用世界（RFC-0003）

`theseed.session.shared.SharedWorld` 把一個世界包變成多人共用的一個世界：世界層（世界時鐘、`scope: world` 旗標、共用旗標、世界事件紀錄、版本號）只有一份，玩家層（所在區域、個人旗標、對話歷史、世界事件游標）每位玩家各一份。

```python
from theseed.world import zones_of_pack
from theseed.session.shared import SharedWorld

zones, lock = zones_of_pack("path/to/pack")             # 一個世界包的區域，依 zone_id（不合 seed audit --strict 的跨區檢查、或混了兩份 world-pack.yaml 就拒絕；前置條件分析的警告不拒絕）
world = SharedWorld.create(zones, save_dir="saves/world", pack_lock=lock)   # 或 SharedWorld.open(zones, "saves/world", pack_lock=lock)
# 沒給 memory 時，NPC 記憶存在同一個存檔目錄（SqliteStore，world.close() 時關閉）；memory=False 則不記憶
world.add_player("alice", "阿石", "zone-a")
world.add_player("bob", "小滿", "zone-b")
result = world.act("alice", "我在燈塔工具間的木箱裡找到銅盤。", text_model)   # TurnResult，與 Session.act 相同
# 模型提出 relic_found 並通過守門時，result.flags_set == ("relic_found",)：共用旗標成立（zone-a 是它的 owner 區）
world.advance_clock(5)                                   # 世界時鐘只有伺服器推進；玩家的 wait 不快轉它
world.visible_events("bob"), world.unseen_events("bob")  # 玩家可見的世界事件與游標
world.close()                                            # 正在提交的回合連同記憶做完；之後任何會改變世界或記憶的呼叫都是 WorldNeedsReopen
```

模型還在回答的回合不會提交，也不會再送出任何請求。不給 `save_dir` 的世界只在記憶體，`close()` 之後一樣什麼都不能改。交給世界的 `SqliteStore` 在世界關閉前只屬於它。

- `flag_rules.scope` 選填：`player`（預設，向下相容）或 `world`。作用域與跨區可讀是兩個獨立的維度：共用旗標（RFC-0002 `shared_flags`）的作用域由 owner 區規則的 `scope` 決定，沒寫就是 `player`。`scope: world` 的共用旗標存在世界層的 `shared_flags`，所有玩家在任何區都讀得到 `<owner>/<flag>`；`scope: player` 的共用旗標存在成立它的玩家的玩家層（旗標本身在 `personal_flags[<owner>]`，`<owner>/<flag>` 在玩家存檔的 `shared_flags`），只有那位玩家在其他區讀得到——A 在 zone-a 收下信物，A 到 zone-b 讀得到，B 讀不到，要自己去拿。單人遊玩不受 `scope` 影響。
- 互斥只在同一層裡檢查：世界旗標不能與已成立的世界旗標（含共用旗標）互斥，個人旗標不能與自己的個人旗標互斥，所以同一層（世界層或某位玩家的個人層）裡不會有兩個互斥的旗標。互斥對的兩端必須是同一個作用域：個人旗標與世界旗標（共用旗標依 owner 區規則的 `scope`）互斥是 `seed audit --strict` 的錯誤（區內在該區的驗證、跨區在 `## ✗ shared flags`），`zones_of_pack` 也拒絕載入，所以共用世界不會遇到跨層的互斥對；執行期仍只在同一層裡檢查。世界層跨區也是同一層：zone-b 的世界旗標排除共用旗標 `zone-a/relic_found` 時，不論先敲潮鐘還是先找到銅盤，後成立的那一個都會被拒絕（owner 區提交時也檢查別區宣告的配對），`open` 與 `import_save` 也拒絕兩者並存的世界層。單人遊戲也一樣：世界包宣告了 `shared_flags` 時，`seed play`／`seed preview` 會載入區域所屬的整個世界包（`World.join_pack(zones)`，`zones` 是 `zones_of_pack` 的結果）；任何一區驗證失敗或全包檢查不過，就拒絕開始與恢復，並指出那一區與第一個錯誤（RFC-0002 §2.4）。沒有宣告 `shared_flags` 的世界包只載入要遊玩的那一區，別區的錯誤或互斥衝突不影響它。存檔裡其他區的旗標由 `SaveGame.resume` 交給 World（`World.zone_flags`），所以跨區的世界層配對（世界旗標 vs 他區共用旗標）兩種順序都擋，正常遊玩不會寫出共用世界無法匯入的存檔。個人層的跨區配對也一樣（`World.player_pack_pairs`，RFC-0002 §2.4）：zone-b 的個人旗標排除 zone-a 的個人共用旗標時，單人遊玩不論先後都拒絕後成立的那一個；共用世界在同一位玩家的玩家層裡判定（A 成立了一端，不影響 B 成立另一端），`open` 也拒絕同一位玩家的玩家層同時有兩端。自行建立 `World` 的主機不必自己呼叫 `world.join_pack(zones)`：`SaveGame.start` 與 `SaveGame.resume` 會替它加入，整包載入失敗就以 `SaveError` 拒絕；沒有先 `start` 或 `resume`，`SaveGame.write` 一律拒絕；主機自己設了旗標、使存檔會同時有互斥的兩端時，它也拒絕。只有不存檔的主機要自己呼叫。`requires_flags` 則可以引用任何作用域：世界旗標可以需要個人旗標（持有鑰匙的玩家打開城門，之後對所有人成立）。
- 全包檢查以每個 `world-pack.yaml` 所在的目錄為範圍（RFC-0002 §2.5）：`seed audit` 的對象底下並排幾個世界包時各查各的，可以有相同的 `zone_id`，錯誤前面寫出是哪一個世界包（`world pack 'one': …`）；沒有 `world-pack.yaml` 的區域合成一組。分析的工作量預算仍以整次稽核計算。世界包放在另一個世界包裡是錯誤。
- 各區的主週期長度必須相同（RFC-0003 §2.2）：`cycles` 的第一個週期各時段分鐘數的總和，沒有宣告 `cycles` 的區域是預設的 1,440 分鐘；時段劃分、其他週期與天氣可以不同。長度不同時，`SharedWorld.create`／`open`／`import_save` 都以 `SharedWorldError` 拒絕並列出各長度的區域。宣告了 `shared_flags` 的世界包，這也是 `seed audit --strict` 與 `zones_of_pack` 的錯誤（RFC-0002 §2.5）；沒有宣告的仍可單人遊玩。
- 前置條件同時含互斥對兩端的旗標或 NPC 是**錯誤**（RFC-0002 §2.5）：旗標不會撤回、互斥是雙向的，兩端不可能都成立，所以那個旗標永遠無法解鎖、那個 NPC 永遠不會登場。前置條件一路往下找（含 `npc_present` 的 NPC 的 `appears_when`），也包含被檢查的旗標本身。區內的由該區的驗證報出；跨區的由 `seed audit --strict` 與 `zones_of_pack` 報出（`theseed.pack.analysis.cross_zone_validate`，每行開頭是 `zones/<zone_id>: `），互斥對宣告在哪一區都一樣。兩端都是個人旗標時，不展開中途經過的世界旗標的前置條件：共用世界裡它可能由另一位玩家成立（RFC-0003 §2.5）。前置條件成環也是錯誤。只有分析用完工作量預算、沒有全部找完時才是警告（`Zone.warnings`、`Zone.unfinished`；`zones_of_pack(root, warnings)` 加進傳入的清單）：`seed audit` 列在 `## ⚠ checks that were not finished` 下，`--strict` 時算失敗（`## ✗`，結束碼 1），因為沒有人能說那裡沒有問題；`seed play` 與 `seed preview` 印到 stderr。跨區的循環與互斥對共用同一個預算。
- 同一區域的回合排隊依序執行（每區一條佇列），不同區域並行；一位玩家同時最多一個回合（`PlayerBusy`）。提交時世界層的版本若已改變（別的回合成立了世界旗標、或時鐘推進），回合以新的世界狀態重新驗證旗標與登場條件：不通過就作廢並請玩家重試，通過才提交。只改玩家層的回合（成立個人旗標、或沒有成立旗標）不遞增版本，所以不會讓別區進行中的回合重新驗證；世界的 `turn` 與提交標記照樣前進。
- NPC 記憶事件多一個選填的 `audience`：`world`（引擎確認的公開場面、世界旗標成立）或 `player:<id>`（對話、個人旗標）；同一回合同時成立世界旗標與個人旗標時，`witnessed` 事件依內容拆成兩筆（世界旗標那筆是 `world`、個人旗標那筆是 `player:<id>`），一筆事件不會含有兩種 audience 的內容；`world` 事件只含白名單：在場名單只列 `appears_when` 不含 `player` 旗標的 NPC，世界旗標只寫 id、不附任務檔的觸發說明；只對個別玩家登場的 NPC 自己記下的那筆、以及公開事件省略的內容（那個 NPC 在場、觸發說明）都寫成本回合玩家的 `player:<id>` 事件；召回只讀 `world` 與本回合玩家的 `player:<id>`，核心印象也只顯示本玩家讀得到的行（手寫行不依據任何事件，不顯示給任何玩家）。沒有 `audience` 的舊事件屬於單人存檔的原主。
- NPC 記憶依 `audience` 分組存放（RFC-0003 §2.3）：`memory/<npc_id>/world/` 是世界那一組，`memory/<npc_id>/players/<玩家>/` 是每位玩家一組（`VENDOR` 的在 `memory/zones/<zone_id>/<npc_id>/` 底下同樣分組；玩家 id 含大寫時目錄名是小寫加上識別碼，避免只差大小寫的 id 撞在一起）。每一組有自己的 `events.jsonl`、`core.md`、`consolidation.md`、`.lock` 與 `version`（建立時的隨機識別加寫入次數），層級上限各自計算（世界那一組裡，引擎確認成立的世界旗標先保留，一般回合的公開場景用剩下的名額；旗標本身就超過上限時才彼此比較，核心印象同樣）；事件編號整位 NPC 共用一個 `next_id`。召回只讀本回合玩家與世界這兩組，合起來評分、合用一次召回的上限，別的玩家的事件不讀也不影響排序；整理時各組獨立，讀不了或寫不進去的那一組維持原樣，其他組照常整理，回合註記只說有幾組與錯誤類型，不說是誰的；請求裡的核心印象兩組各半，用不完讓給另一組。NPC 同一回合記下的公開與私人兩筆 `witnessed`，私人那筆（或依據它的核心印象行）真的送出時，公開那筆才不送。公開那筆把玩家寫成「一位玩家」，私人那筆寫「玩家」；敘事者的記憶規則說明「一位玩家」不一定是眼前這位（舊的公開事件仍寫「玩家」，也一併說明）。
- 舊版的共用世界每位 NPC 只有一份混在一起的記憶，`open` 在所有核對通過之後把它拆成上面的分組（結果列在 `world.notes`；中途停機，下次開啟會重做並得到同樣結果；拆不了的 NPC 先不使用，之後每次用到再試）。事件原樣移到自己那一組；舊的 `core.md` 與 `consolidation.md` 混著所有玩家的內容，不沿用：核心印象由各組自己的事件重建，舊的整理紀錄、讀不懂的行、依據別人事件的推論都刪除。單人存檔的配置不變。
- 記憶的步調：`SharedWorld.create`／`open`／`import_save` 與 `Session` 的 `memory_pace=MemoryPace(half_life_days=1, consolidate_days=1)`，單位是世界的一天（主週期）：過 `half_life_days` 天，記憶的份量減半；每 `consolidate_days` 天整理一次。預設各 1，就是原本的行為。世界時鐘走得比現實快時調大，例如現實 4.4 小時是一天，用 `MemoryPace(6, 5)`：約 26 小時減半、約 22 小時整理一次。它不寫進存檔，每次開啟都要給，可以隨時改
- 天氣與時鐘的步調：同樣三個入口的 `weather_pace=WeatherPace(minutes=30, stay_percent=0)`（`theseed.world`；`World` 也收）與 `clock_rate=None`。前者是每幾世界分鐘抽一次天氣、有百分之幾的機會維持原樣；天氣仍只由時鐘與種子推得。另有 `clock_step=1`，時鐘一次推進幾分鐘：會被跳過的短時段不會說還有多久才到。`clock_rate` 是玩家的一分鐘裡世界走幾分鐘：給了之後，請求裡的「還有多久」換算成玩家的時間，玩家等時間時多一段【等時間】。`SharedWorld.hour(zone_id)` 是同一刻、同一步調的那一區，給部署端顯示用。都不寫進存檔；不給就和以前一樣
- 同一區的回合：同樣三個入口的 `zone_turns=1`，同一區最多同時進行幾個回合（RFC-0003 §2.6）。`act` 的 `again` 是一個函式：回合提交時世界已經變了、站不住腳，就問它要不要以最新的世界重跑一次；不給就照舊作廢。`SharedWorld.day_owed(zone_id)` 說下一個回合是不是要處理跨日（它會獨占整區）
- 每一筆整理紀錄（改前備份）記下寫入時間，`SharedWorld.expire_memory_backups(before)` 刪掉早於 `before` 的，事件帳不動；主機要定期呼叫。`SqliteStore.prepare_consolidation`／`commit_consolidation` 把整理分成「算出結果」與「寫回」兩步，寫回時那一組的版本已不同（被別人寫過、被刪除、刪除後重建）就丟棄。
- 已提交的狀態：`SharedWorld.committed_view(player_id)` 回傳同一刻的世界層與玩家層（`CommittedView(layer, player)`，只能讀），不含正在寫入、可能撤回的內容；`appearing(state, layer)` 可以用同一份世界層判斷。不要拿著 `commit_check` 會取的鎖呼叫它
- 移除玩家：`SharedWorld.remove_player(player_id, records=…)` 依序 (a) 在玩家檔標上 `removing`、(b) 呼叫 `records(player_id)` 讓主機刪掉自己對這位玩家的紀錄、(c) 從 `world.json` 拿掉提交標記、(d) 刪除玩家檔。(a) 之前中斷什麼都沒變；之後中斷，這位玩家的其他操作都丟 `PlayerRemoving`（刪除他的話不受影響：`trim_history` 與 `forget_player_memory` 照常），再呼叫一次就做完，下次 `open` 也會跳過他的核對（主機的 `verify` 看 `world.removing`）並做完剩下的步驟，主機的那一步由 `open(finish_removal=…)` 提供。主機那一步失敗過而還沒做完時，`add_player` 用同一個 id、或不帶 `records` 再呼叫 `remove_player`，都丟 `PlayerRemoving`：帶著 `records` 再呼叫一次才會往下做。沒移除完的玩家檔還在磁碟上，所以照樣占一個玩家名額；加入只差大小寫的 id 時（有些檔案系統會當成同一個檔）先把它清完，清不了一樣丟 `PlayerRemoving`。會拒絕新玩家的事（重名、滿員、主機還欠的步驟）都在清之前問完；清到一半或新玩家檔寫不進去時，把清掉的放回去，存檔和加入前一個位元組都不差。呼叫開始時的那位玩家若已被別的呼叫移除，晚到的那一次丟 `UnknownPlayer`（沒有呼叫 `records`），不會動到之後用同一個 id 加入的新玩家。加入時寫檔回報失敗，以磁碟上的玩家檔為準：檔案已經寫成就算加入，沒寫成就丟原本的錯，看不出來就要重新開啟世界。
- 玩家要求刪除自己的記憶：`SharedWorld.forget_player_memory(player_id)` 用 `_check_player_id` 檢查 id，從頭到尾拿著這個 id 的玩家鎖，人在不在世界裡都一樣（回合進行中會 `PlayerBusy`；刪除期間用同一個 id 加入的人，做完之前出手也是 `PlayerBusy`）。世界鎖只在清玩家檔時短暫拿著，等 NPC 記憶的鎖時不拿，其他玩家照常玩；每一組記憶最多等 10 秒。接著呼叫記憶庫的 `forget_audience("player:<id>")` 並回傳移除的事件數（世界沒有記憶時回 0）。以 `memory=False` 或另一個記憶庫開啟時，存檔自己的 `memory/` 照樣處理：刪除、備份到期、回到較舊的存檔都包含它，只是不召回也不寫入。它先標記這位玩家「刪除中」，再逐一取得每位 NPC 記憶（含區域 VENDOR 目錄）裡他那一組的鎖（等正在寫那一組的整理寫完），刪掉整組：事件、核心印象、`consolidation.md` 裡的備份、中斷的寫入留下的暫存檔，所以記憶目錄裡的任何檔案都不剩那些文字；以玩家 id 命名的目錄也一起移除（Windows 上無法確定能移除可能開著的鎖檔，會留下只有空 `.lock` 的目錄）。刪除前就算好的整理結果、刪除完成前就開始的寫入，之後都寫不回來。其他組不動。`forget_audience` 只接受 `player:<id>`（`world` 或 `None` 會被拒絕，`MemoryRuleError`）。世界層與玩家檔的對話歷史不由它改動（見 `remove_player`、`trim_history`）。
- 世界事件的文字不寫玩家名稱或 id（RFC-0003 §2.3）：私人事件寫「玩家在 <區域名> …」，公開事件寫「一位玩家在 <區域名> …」。私人事件另有內部欄位 `zone`（區域 id）與 `actor`（玩家 id），只供營運查證，沒有程式讀它們；`visible_events`、`unseen_events` 不輸出它們，公開事件沒有。舊的 `world.json` 事件在開啟時補上這兩個欄位、文字改成不含名稱，之後寫回就是新形狀。
- 其他玩家與本回合（RFC-0003 §2.4）：隔離靠輸入端，其他玩家的任何資料都不進這個回合的模型輸入（§2.3）；台詞的說話者只能是本回合登場的 NPC（`valid_turn`）；共用世界的敘事規則第 17 條多一句（`prompts.ABSENT_RULE`）：玩家提到、但不在登場名單、前文也沒有在場的人，此刻不在場，對任何名字都一樣。引擎不拿玩家名稱去比對行動、敘事或選項：會誤傷用到同一個詞的回合、會讓人挑名字來害別人的回合作廢，而且有沒有被擋本身就說出誰在這裡。單人 session 的規則不變（`system_rules`）。同名、正規化後相同的名字（相容字形、不可見字元、大小寫；`fold_name`）、只差大小寫的玩家 id 都不能加入；玩家 id 也不能是 Windows 的裝置名稱（`con`、`nul` 等）。
- 名稱政策：SDK 只看格式與唯一：顯示名稱正規化後至少 2 個字元（`MIN_NAME_CHARS`）、單行、字詞間只有單一空白、前後沒有空白；`add_player`、`import_save` 與 `open` 用同一條規則。**名稱政策的其餘部分（長度、保留字、冒名）由主機伺服器負責**。
- 存檔：`world.json`（`the-seed/world-save/v1`：世界層、各區的 `world_flags` 與 `consolidated_day`、`scope: world` 的 `shared_flags`、每位玩家最後一個已提交回合的標記 `commits`、事件紀錄、版本號）、`players/<id>.json`（`the-seed/player-save/v1`，含自己的 `commit` 標記、這位玩家成立的 `scope: player` 共用旗標 `shared_flags`（沒有這個鍵的舊玩家檔視為空））與 `memory/`。可寫的世界從 `create`／`open`／`import_save` 到 `close()` 一直持有存檔目錄的獨占鎖（`.lock`，與單人存檔的鎖相同）：同一份存檔的第二個世界不論在同一個行程或別的行程都以 `SaveError` 拒絕，要重新開啟就先 `close()`；行程結束時鎖自然放開。`close()` 會等正在寫的那一件事做完（回合從提交到寫完 NPC 記憶算一件），之後這個世界的任何變更，包含刪除記憶與清理備份，都是 `WorldNeedsReopen`，不會回報成功；主機自己提供的記憶庫也一樣，舊的世界碰不到。一個回合提交先寫玩家層、再寫世界層（`commits` 記下這一回合；有世界層變更時版本號遞增）；寫世界檔的呼叫失敗或被中斷時，以磁碟上的 `world.json` 為準：檔案已經換成新的（例如 rename 之後才出錯或收到中斷）就算這一回合已提交，不會被下一次提交蓋掉（時鐘推進也一樣）；時鐘推進確認已寫入時正常回傳（不再丟出寫入時的錯誤，呼叫端不會因重試而推進兩次；中斷仍照樣丟出）；回讀失敗會重試 3 次（`READ_BACK_TRIES`）；讀不回 `world.json` 而無法判斷時，這一回合**不會**回報 committed，而是丟出 `CommitUnknown`（提交狀態未知），這個 `SharedWorld` 之後的回合、時鐘推進、`enter`、`add_player` 一律丟 `WorldNeedsReopen`，直到重新 `open`（以磁碟為準）；時鐘推進也一樣。回讀本身被中斷（`KeyboardInterrupt`、`SystemExit`、asyncio 的 `CancelledError` 等）時，一樣把記憶體裡的世界層放回、標記需要重開（`needs_reopen`）並放開世界鎖，但丟出的是**原本的中斷**，不是 `CommitUnknown`：主機只捕捉 `CommitUnknown` 的話接不到這種情況，要在中斷之後檢查 `world.needs_reopen`，不是 None 就重新 `open`。沒換成就是沒寫入，世界層回到這一回合提交時的那一層（不會退回比當下更舊的版本，別人已提交的結果不受影響），玩家檔寫回原狀；就算寫回也失敗，重開時玩家檔的 `commit` 與世界層不符就回到 `previous`，不論之後世界版本走到哪裡，半個回合都不會復活。`players/` 裡當機留下的暫存檔（`.seed-save-*.tmp`）會略過。開檔時也核對旗標的層級與宣告、同一層的互斥、對話歷史的格式、名稱與 id，並把 NPC 記憶帶回世界層的已提交回合數（比它新的記憶是放回舊 `world.json` 留下的，丟棄）。`create` 不接受已經有玩家檔或 NPC 記憶的目錄。`create`、`open`、`import_save` 只接受一個世界包的區域（區域的 `world_id` 不只一個、或讀自不只一份 `world-pack.yaml`，就在讀寫任何東西之前丟 `SharedWorldError`）；`open` 只接受同一個世界的世界包（manifest 的 `world_id` 與存檔不同就是 `SaveError`，即使區域 id 與旗標都一樣）；給了 `pack_lock` 就和存檔的鎖比對，世界包改過時丟 `PackChanged`，`accept_pack_change=True` 才開啟並寫入新的鎖（下次開啟就不必再接受），變更列在 `world.notes`（記憶回捲的結果或失敗也記在這裡）。接受變更時，各區不再宣告的旗標（包括改了 `owner` 的共用旗標在舊 `owner` 區的那一份）從世界層、每位玩家的個人旗標與回滾副本 `previous` 移除（RFC-0002 §2.6）：世界旗標逐一列在 `world.notes` 最前面，玩家的只寫人數與區域。移除後的檔案在這次開啟就寫好（先玩家檔，最後才是帶新鎖的 `world.json`）；有一個寫不進去就丟錯，存檔仍是「還沒接受變更」的狀態，再開一次即可。作用域改了的旗標、世界包裡已沒有的區域，照舊拒絕。`SharedWorld.open(..., verify=...)` 在世界與所有玩家都在記憶體裡建好之後、這次開啟會做的任何寫入之前（回退的玩家檔寫回、舊事件改寫的 `world.json` 寫回、超過世界回合的記憶裁切）呼叫 `verify(world)`；它丟例外時什麼都不寫，關閉存檔與這次開啟自己開的 store，例外原樣往外傳。
- 玩家檔也記下所在區域 `zone`、去過的區域 `visited`、待顯示開場的區域 `opening`、玩家層版本 `state_version`（RFC-0004 §2.4）。`SharedWorld.enter` 一次原子寫入改完這四項，不動提交標記與 `previous`；回合提交在同一次寫入裡把 `state_version` 加一、清掉該區的 `opening`。不是回合的寫入（換區、裁切）失敗時讀回玩家檔判定；讀不回來就丟 `PlayerFileUnknown`，之後這位玩家的回合、換區與其他變更都拒絕，直到 `settle_player(player_id)`（或下一次變更）讀回成功，以檔案為準，其他玩家照常。原本自己記這些的主機，在 `open(verify=…)` 裡用 `adopt_player` 交給還是舊格式的玩家檔。
- 見過的 NPC：玩家層的 `met_npcs`（區域 → `npc_id` → 見面時顯示的名稱）記下在已提交的回合裡對這位玩家說過話的 NPC（`TurnResult.speakers`），與回合同一次寫入、一起回到 `previous`。`SharedWorld.has_met(state, npc)` 要 id 與名稱都和目前的世界包相同才算；`SharedWorld.appearing(state)` 給出這位玩家所在區域現在能登場的 NPC。沒有這個鍵的舊玩家檔照常開啟，下次寫入才加上；加上之後舊版 SDK 會拒絕那個檔。
- 段落：`TurnResult.passages`（`gate.Passage`：`kind`、`start`、`end`，台詞另有 `name`）是 `text` 裡每一段的位置，以碼位計；前 `body_chars` 個字是本文，之後是建議行動。`act(commit_check=…)` 的檢查函式若收關鍵字 `written`，會在寫入任何東西之前拿到這個回合寫下的內容（`engine.Writing`）。
- `act(withheld=…)`：主機無法擔保的舊敘事，以那一回合的提交標記指名（對話歷史裡引擎的回覆帶 `commit`，模型看不到）；沒有標記的（更早的紀錄、各區的最後一段敘事）用 `<zone_id>/<reply_digest(text)>`。這個回合的任何模型請求都不帶它、它回應的行動，以及它留下的最後一段敘事；玩家層本身不改。兩回合的文字相同時，標記不會認錯人。`SharedWorld.holds_replies(player_id, withheld)` 說玩家層與 `previous` 裡還有哪幾個。
- 對話歷史每位玩家每區一份（RFC-0003 §2.1）：玩家檔的 `zones.<zone_id>` 放這一區的 `history`、`planner_history`、`planner_recent`、`last_outcome`（`PlayerState.talks`；`state.history` 等是目前所在區域的那一份）。回合只帶入所在區域的，換區不會把前一區的人與景帶進來，回到舊區時接得上那一區的對話。`SharedWorld.trim_history(player_id, keep=…, planner_keep=…)` 依保存期或玩家要求裁切（未提交而寫不回去的回合、寫到一半留下的暫存檔也一併清掉，清不掉就丟錯，主機不能當成刪完了）：`keep` 是一個數字（每一區都留這麼多則）或 `{zone_id: 則數}`（沒列的區域不留），玩家層與回滾副本 `previous` 一起裁；某區的規劃歷史一則都不留時，那一區的規劃摘要與結果也清掉。舊玩家檔只有一份歷史，開啟時歸到玩家所在的區域並寫成新的形狀。
- 上限：玩家輸入最多 2000 字（`MAX_PLAYER_INPUT_CHARS`）、`history_turns` 最多 32（玩家檔每一區各留最後 32 回合的對話；兩份對話歷史、所有區域合計最多佔玩家檔上限的 1/4（`HISTORY_SHARE`），`previous` 也一樣，超過就從最舊的回合丟起，別的區域的先於目前區域的，單一回合本身就超過時那一回合不留在歷史裡，所以前面的回合再長，短回合永遠存得下）、規劃者文字與 `last_outcome` 寫檔前先截到存檔允許的長度、一個世界最多 4096 位玩家（`MAX_PLAYERS`）、世界事件紀錄的公開事件與私人事件各留最新 1000 筆，互不擠占（編號往下接，游標是事件編號；回合提交時游標只推進到回合開始時讀到的最後一筆，等待模型期間別人新增的事件、這個回合自己的事件都算未讀）；撞到存檔大小上限時該回合作廢，註記寫明原因，世界維持存檔的樣子。
- `SharedWorld.import_save(zones, legacy_dir, save_dir, player_id=..., name=...)` 把單人 `the-seed/save/v2`（或 v1）匯入成一位玩家的共用世界：旗標依 `rule_scope` 分層；該區目前沒有宣告的旗標不匯入並列在 `world.notes`（例如改 `owner` 後舊 `owner` 區留下的）；共用清單依目前的世界包與 owner 區快照重新計算（不照存檔的 `shared_flags`）。寫入任何檔之前依全包互斥索引檢查世界層與這位玩家的玩家層，衝突就 `SaveError` 並指出那一對；來源含沒有 `zone_id` 的區域（鍵 `""`）也拒絕並指出它。讀取來源期間持有它的 `.lock`（與遊玩 session 的鎖相同），存檔正在使用中就拒絕。記憶事件一律改成 `player:<id>`（不管原本寫了什麼 audience），而且只帶入存檔已提交的部分（回合數超過存檔提交點的事件與依據它的推論不帶入，與單人續玩時丟棄的相同）。放進各 NPC 屬於這位玩家的那一組。只讀 NPC 目錄裡的帳本與整理紀錄：`core.md` 不複製，由規則從改寫後的帳本重建；`next_id` 不複製，下一個事件編號由帳本決定，所以存檔裡的任何一行都不能預先引用別的玩家之後會拿到的事件編號。區域 id 含 `/` 的舊存檔（v1 遷移而來）也能匯入。只匯入世界包裡有、而且記憶放在那個位置的 NPC；`VENDOR` 的事件分鐘夾到匯入後的世界時鐘（存檔目前區域的時鐘），跨區共用的照 `elapsed_minutes` 平移保留間隔（世界時鐘 −（`elapsed_minutes` − 原時間），不早於 0、不晚於世界時鐘）；帳本裡有超過 `e-99999999` 的事件編號就拒絕匯入（編號沿用，下一個編號接在最大的之後）。匯入先在目標目錄放一個標記 `import.json`、最後才寫 `world.json` 並拿掉標記，所以中途失敗的匯入可以直接重試；目標目錄就是來源存檔本身（以實際的目錄判斷，不看路徑）、已有單人存檔（`index.json`），或有玩家檔、NPC 記憶而沒有標記，都拒絕匯入，什麼都不改；有標記時，裡面有別的玩家檔、或有來源存檔沒有的 NPC 記憶，也拒絕。反向匯出不支援。
- 主機可以指定 NPC 的記憶等級：`SharedWorld.create`／`open` 的 `npc_tiers`（`{npc_id: tier}`）優先於世界包（`TierPolicy` 的「明確給定」）；沒有列出的 NPC 照人格檔，沒有人格檔就是 `AMBIENT`。它不寫進存檔，每次開啟都要給；啟用記憶時，共用世界依記憶庫實際採用的分級檢查，每位缺少可作目錄名的 `zone_id` 的 `VENDOR` 在 `world.notes` 提示一次，不拒絕開啟。某位 NPC 之後不再記得事情時，已有的記憶留在原處、不讀取，玩家要求刪除與回到較舊存檔時照樣處理得到。
- 日終整理以區為單位，由世界層記住（RFC-0003 §2.3）：`world.json` 的 `zones.<zone_id>.consolidated_day` 是那一區最後處理過的一天。一天結束後，那一區的第一個回合（不論哪位玩家）整理該區名冊裡的 NPC，每個 NPC 的每一組各自整理，之後的回合不再重做；別區的回合不會把這一區的那一天算成已處理。整理在回合開始時只算在記憶體裡，那個回合的召回與核心印象就用整理後的內容；回合提交後，日子隨 `world.json` 寫入（不遞增 `version`），整理結果先寫進各組，再追加這個回合的新記憶。回合作廢時什麼都不寫，下一個回合重算。提交後、寫記憶前中斷，記憶維持整理前的樣子，留待下一次整理。新加入世界包的區域把當下的一天當作已處理。匯入單人存檔時，各區一律設成世界時鐘所在的那一天。舊存檔的日子記在玩家檔裡，開啟時取各玩家在那一區最晚的一天寫進世界層。
- 格式相容：`the-seed/world-save/v1` 的 `commits` 與 `the-seed/player-save/v1` 的 `commit`（含 `previous` 裡的）是必填鍵；這兩個格式在本分支之前沒有發佈，更早的開發版本寫出的同名檔案會被拒絕，需要重新建立或匯入。對話歷史裡引擎的回覆另帶 `body_chars`（這段文字的前幾個字是正文，其餘是選項；下一回合判定「與上一回合幾乎相同」只看這段正文），沒有這個鍵的舊玩家檔照樣讀得進來，以文字切開判定。回覆還帶 `commit`（那一回合的提交標記），舊玩家檔沒有，照樣讀得進來；加上之後舊版 SDK 會拒絕那個檔。
- 這個原型只有程式內 API 與鎖，沒有 HTTP（另由 RFC 處理）。

### 還沒接上的部分

- **語音與聽寫**：`seed play` 的 `--speech-model`、`--speech-base-url`、`--transcription-model`、`--transcription-base-url`（以及 `--models` 裡的 `speech`／`transcription`）會照規則檢查、放進 `ModelSet`，但 `seed play` 還是純文字的，目前沒有任何流程呼叫它們；要用語音或聽寫，在程式裡從 `ModelSet.speech`／`ModelSet.transcription` 取用（`theseed.llm`）。用到的是決策與向量模型（記憶召回的第二條路線）。
- **試探的決策模型裁判**：`seed probe` 的裁判是文字生成模型（`TextGeneration`，與敘事者同一個端點，`--judge-model` 選模型）。設計上裁判也可以是決策模型（`Decision`），這個版本不提供，延到之後的版本（到時候一樣要守逐字引用的 evidence 規則）；決策模型目前只用在記憶召回的篩選。
- **區域重置與換區指令**：`MemoryStore.reset_zone(zone_id)`（清空 VENDOR 在某個區域的記憶）只有 API。`seed play` 沒有另行定義的換區指令；把同一份 `--save` 指向另一個區域的目錄就會載入那一區的快照（沒有就從頭開始）並帶著共用旗標，`seed play --save DIR` 不指定區域時從存檔的 `current_zone` 續玩。

### 命令列

```bash
seed validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
python -m theseed.cli validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir   # 同 seed
seed audit kernel/runtime/examples/mistweir --strict
seed preview kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
seed play <zone> --pack-root <pack> --base-url <url> --model <name>      # 金鑰只從 SEED_LLM_API_KEY 讀
seed play <zone> ... --user-agent my-game/1.0          # 換掉預設的 User-Agent（the-seed/<版號>）
seed play <zone> ... --header 'X-Example-Session={session}'   # 額外的請求標頭（可重複）；{session} 是這個 session 專用的 id
seed play <zone> ... --save saves/one                  # 每個動作後寫存檔（index.json 與區域檔）；目錄裡已有存檔就接著玩
seed play --pack-root <pack> ... --save saves/one      # 不指定區域：從存檔的 current_zone 續玩
seed play <zone> ... --memory saves/one                # 同上，另外記 NPC 記憶（--memory 就是同一個存檔目錄）
seed play <zone> ... --memory saves/one --decision-via-text   # 記憶召回用文字模型代答篩選；--models FILE 一次設定全部能力
seed play <zone> ... --memory saves/one --decision-endpoint <完整 URL> --decision-model <name>   # 篩選交給型別化問題的決策服務
seed play <zone> ... --save saves/one --accept-pack-change    # 世界包在存檔後改過：列出改了哪些檔，確認後才接著玩
seed preview <zone> ... --memory saves/one             # 這個存檔下一回合請求的預覽，含 NPC 的記憶區塊；只讀：不建目錄、不寫檔、不記錄、不整理
seed fights <zone> --pack-root <pack> --times 5        # 這一區 foes.json 的對手：三種打法的勝率，和幾場引擎寫的戰鬥；不呼叫模型
seed probe <zone> --pack-root <pack> --dry-run
seed nexus keygen --keys keys/ --deployment mw-main --world mistweir-example > trust.yaml   # 私鑰 0600，只印公鑰
seed nexus trust-entry --key keys/<key_id>.key --world mistweir-example   # 從金鑰檔重印信任清單項目
seed nexus export character.json --pack <pack> --key keys/<key_id>.key --ledger state/ \
    --target-world <target world_id> > packet.json         # 簽章的 v2 封包：只給那個世界，7 天後過期（最多 30 天）
seed nexus verify packet.json --trust trust.yaml
seed nexus import packet.json --pack <target pack> --trust trust.yaml --ledger state/ --deployment mw-main   # 先印出再記錄
                                                       # --deployment 必填：本部署 id（keygen 給的那個）；結束碼 1：被拒絕；3：系統錯誤
                                                       # 原世界快照不能還原時拒絕（home_not_restorable）；--as-visitor 明確改當訪客
seed nexus status <avatar_id> --ledger state/          # 原世界：角色是否外出中、帶走的封包何時過期；不建立目錄
seed nexus release <avatar_id> --ledger state/ --deployment mw-main [--packet <packet_id>]
                                                       # 只撤銷本部署的一次匯出：放棄快照，或撤銷訪客的離開紀錄
seed nexus --test                                     # 舊版 v1 轉換器
seed nexus --convert avatar.json --target ballistic_frontier  # 舊版 v1；與 MCP 的 nexus_convert 同一套輸入規則
seed-mcp --root kernel/runtime/examples/mistweir
seed-mcp --root <pack> --checkout <the-seed 的 clone>          # 不是從 checkout 安裝時，指定範本與規格的來源
```

`seed preview` 不呼叫任何模型，所以它印的是下一回合請求的預覽，與遊玩時實際送出的有三處不同：

- 規劃者的請求照實印出，但敘事者的請求最後是一份標明為佔位的規劃（規劃者的回答還不知道）。
- 敘事者的 schema 列出所有此刻可登場的 NPC（遊玩時是規劃驗證後的登場名單）。
- 人格檔案區塊則印出每一位有人格檔案的 NPC，包括此刻還不能登場的（遊玩時只附本回合登場的 NPC，預覽的附註會說明）。

有 `--memory` 時，記憶區塊召回的是這兩份名單合起來的 NPC（此刻可登場的，加上有人格檔案但還不能登場的），只用第一條路線（關鍵字）召回，不呼叫決策與向量模型。

### 請求標頭

模型請求一律帶 `User-Agent: the-seed/<版號>`（現在是 `the-seed/0.2.0`），不用 HTTP 函式庫的預設值：有些服務會直接拒絕函式庫的預設值。

`seed play`／`seed preview`／`seed probe` 的 `--user-agent`，或 models 設定檔的 `user_agent`（最上層是全部能力的預設，各能力區段可以各自設定），可以換掉它：只能是可印的 ASCII（不含控制字元，頭尾不能是空白），最多 256 個字元；`--user-agent` 會蓋過設定檔裡的每一個。

有些相容端點需要額外的請求標頭，例如每段對話固定的 session id：`--header 'X-Example-Session={session}'`（`seed play`、`seed preview`、`seed probe` 都有，可以重複給）。

值裡的 `{session}` 會換成一個隨機 id（uuid4）：每個 `Session` 建立時產生一個、整段遊玩都用它，`seed probe` 則是整輪試探共用一個；它只來自亂數，不從金鑰、使用者或世界包推得。

models 設定檔的每個能力區段可以有自己的 `headers`（例如只有文字模型要帶，決策與向量不帶）；`--header` 給的是文字模型，同名（不分大小寫）的會蓋過設定檔裡的。

規則：

- 最多 16 個。
- 名稱必須是 HTTP 的 token，同一個名稱只能出現一次。
- 值只能是可印的 ASCII，不能是空的、頭尾不能是空白。
- 每個標頭的名稱加上實際送出的值最多 1 KiB。
- `Authorization`、`Proxy-Authorization`、`Host`、`Content-Length`、`Content-Type`、`Transfer-Encoding`、`Connection`、`Cookie`、`User-Agent`（請用 `--user-agent`），以及其他控制連線的標頭（`Keep-Alive`、`Proxy-Connection`、`TE`、`Trailer`、`Upgrade`、`Expect`）一律拒絕，不分大小寫。

標頭的值可能帶著 token，所以錯誤訊息、`repr()`、日誌與報告都不會出現它，錯誤只說是第幾個標頭。

### 決策與向量模型

決策也可以交給型別化問題的決策服務（`TypedQuestionsHTTP`）：`--decision-endpoint <URL> --decision-model <name>`，或 models 設定檔 `decision` 區段的 `endpoint` 加 `model`（`endpoint` 與 `base_url`、`via: text` 不能同時給）。

請求原樣送到這個完整的 URL，不另外接任何路徑：`{"model", "state", "questions"}`，其中 `state` 是狀態的精簡 JSON 文字（鍵排序，送出前同樣受 24 KB 上限），`yes_no` 以 `noul` 型別送出，`choice` 送出它的候選物件，`score` 送出各等級的說明（依序，即服務回答時用的標籤）。

回覆裡每一題都要有答案且型別相符：

- `noul` 是 0 到 1 的機率（≥ 0.5 算是）。
- `choice` 必須是列出的候選，機率表只能列候選。
- `score` 的 `legend` 必須依序就是送出的等級說明，答案取機率最高的等級（同分取較低的）。

任何一題不合，整個結果就是 `error`（不引用回覆內容）；多出來的答案不理會。

向量模型也可以用一個完整的 URL 設定：`--embedding-endpoint <URL>`（或 models 設定檔 `embedding` 區段的 `endpoint`，不能和 `base_url` 同時給），因為有些服務的向量端點和文字端點不在同一個基底底下。請求原樣送到這個 URL（不另外接 `/embeddings`），其餘規則相同；有設定 `--embedding-dimensions`／`dimensions` 時照樣送出 `dimensions`。

### 舊入口

每個 `seed` 子指令跑的都是它所取代的舊入口的同一段程式，輸出相同（`tests/test_cli.py` 逐位元組比對）。不安裝也能用：舊的入口（`kernel/runtime/seed_runtime.py`、`kernel/runtime/boundary_probe.py`、`scripts/seed_mcp.py`、`scripts/nexus_convert.py`）會自己把 `sdk/python/*/src` 加進 `sys.path`，參數與輸出照舊，也照舊提供原本的名稱給 import 它們的程式。

## 從 0.1.0 升級

世界包格式向下相容（新的鍵都選填）。下面是會讓舊程式或舊資料出狀況的地方。

**程式**

| 0.1.0 | 0.2.0 |
| :--- | :--- |
| 依賴只有 PyYAML | 多了 `markdown-it-py>=4.3,<5`（與它的 `mdurl`）。`pip install` 會一起裝；用 `--no-deps` 的要自己裝 |
| `theseed.memory.compact` | 移除 |
| `theseed.session.memory.turn_events(recalled=[文字, …])` | `recalled` 是字典：`{npc_id: [(文字, 說的人或 None), …]}`；沒有就給 `{}` |
| 用 `SqliteStore` 的 `Session` 可以直接 `act()` | 要先用開好的 `SaveGame`（`game`）呼叫 `game.start(session)` 或 `game.resume(session, …)`，否則 `SessionHalted`。沒有記憶、或用 `InMemoryStore` 的不變 |
| 同一個記憶庫物件可以給好幾個 `Session` | 只屬於第一個；給第二個是 `MemoryRuleError`，要另開一個 |
| 稽核用完工作量預算只是警告 | `strict=True`（`seed audit --strict`、`audit_pack`）時算失敗 |

`run_audit_report` 的參數順序不變（第五個仍是 `profile_check`，可以用位置傳）；`audit` 的選項和以前一樣只收關鍵字（`profile_check=…`）。兩者新的 `serving` 都只收關鍵字。`PLACE_RE` 留給舊的匯入用，引擎自己已不用它（README 改由 Markdown 解析器讀）。

**送給模型的請求**不再和 0.1.0 逐字相同：開場與地點的讀法、等待中的任務、「只看」的句子與幾條規則都有改，逐項列在 [`server/README.md` 的「升級」](../../server/README.md#升級)。用請求內容當快取鍵或黃金測試的，要重新產生。

**單人存檔（v1）**：新版讀得懂，第一次寫入時改成 v2：`index.json` 加上每區一檔，原本的內容留在 `world.v1.json`，`world.json` 換成一個只說「存檔在 `index.json`」的佔位檔。

- **升級前備份整個存檔目錄**，包含 `memory/`。
- 退回 0.1.0 時，**還原整份備份**。0.1.0 打不開新版寫過的存檔（結束碼 2，`world.json is not a save of this format`），什麼都不會改。**不要刪掉那個 `world.json`**：0.1.0 找不到它就當成新遊戲，開記憶遊玩時會把 NPC 的記憶退回到第 0 回合。只把 `world.v1.json` 改回原名也不夠，`memory/` 已經跟著新版走了。
- 較早的試行版寫的 v2 存檔沒有這個佔位檔；用這一版寫入一次就會補上。

**單人存檔（v2）降版警告**：升級或換到有背包的世界包前，先備份整個存檔目錄（包含 `memory/`）。第一次把頂層 `bag` 寫入 `index.json` 時會有警告：格式名稱仍是 `the-seed/save/v2`，但不認得 `bag` 的舊版 0.2.0 會拒讀（`SaveError`）。這是單向變更；退版請還原升級前的整份備份與當時的世界包，新版進度另存保留。只換回世界包不會移除 `bag`，不要手動刪鍵，也不要對單人存檔用伺服器的 `keep_bags.py`。

**單人存檔換世界包：如何核對一次性補發**

1. 關閉遊戲，分別保留換包前的完整備份和現檔（含記憶）。只把換包前的備份複製到另一個全新目錄。確認副本已有索引及對應的區域檔，別用空目錄開新遊戲。換包不等於格式轉換，不能假定每次換包都會自動留下舊檔。
2. 用修正版和當時要換入的同一份世界包，先在副本上逐區執行 `seed preview <zone> --pack-root <pack> --save <副本目錄>`（原用 `--memory` 就把 `--save` 換成 `--memory`）。先不要帶 `--accept-pack-change`。改動清單不涵蓋其他區域：只改 A 區時，預覽 B 區可能不列任何改動。請逐一核對存檔中各區的清單，尤其是改過的區域。
3. 核對完再用 `seed play` 續玩同一副本，遇到換包提示時，確認改動後才加 `--accept-pack-change` 重跑。即使從沒有提示的區域進入，`/bag` 也可能把跨區補發寫入存檔；剛進遊戲就直接 `/quit` 則不會寫入這次補發。存檔、關閉，再讀同一副本，核對背包及 `index.json` 中的 `bag.once`：符合補發條件的物品只補一次，重讀不能增加。
4. 這只能重試首次換包，不能合併後來的進度。`once` 表示已結算，不是物品發放明細；物品可能已出售、用掉或交件。不要按缺件或餘額刪記號、補物品或覆蓋現檔。沒有完整備份、已有後續進度或無法確認時，保留現檔，不把副本當作修復結果。

## 開發

```bash
python3 -m venv .venv && . .venv/bin/activate
sdk/python/dev-install.sh                    # 依相依順序以 editable 模式裝全部（Windows：sdk\python\dev-install.ps1）
sdk/python/check_install.sh python3          # 兩個全新的 venv：editable 逐一安裝，以及把本機建好的每個 wheel 以檔案交給 pip 一般安裝（不以名稱向套件索引要 SDK 套件，並核對 pip 記下的每個來源；都從它自己複製的一份原始碼建置；只寫、也只刪它自己建的目錄；要複製的原始碼裡有符號連結就拒絕，不跟著連結刪或寫）

python sdk/python/tests/test_import_direction.py
python sdk/python/tests/test_fs.py           # 以及 sdk/python/tests/ 的其他 test_*.py，每個檔案各自執行
python tests/golden/run_golden.py            # 黃金回合：mistweir 的腳本化回合，逐欄比對 tests/golden/mistweir/*.json
python tests/compat/run_compat.py            # 相容：舊入口印出的內容與 main 逐位元組比對，含兩段對本機（127.0.0.1）腳本化模型的 --script 遊玩（刻意的差異見 tests/compat/EXCEPTIONS.md）
```

測試全部離線：模型一律用 `Fake*` 或本機 `http.server` 樁（`test_llm_http.py` 對每一條網路規則各有一個測試）。黃金回合裡 `memory_*` 是開啟記憶的情境；其餘情境就是記憶關閉的引擎，它們的檔案不得改變。

安全與正確性的不變式列在 [`INVARIANTS.md`](INVARIANTS.md)：每一條寫成一句話、只在一個地方執行，並由一張案例表的測試守住。改到其中任何一條相關的程式時，先找到它的測試，讓新情況先在測試裡失敗，再改程式。
