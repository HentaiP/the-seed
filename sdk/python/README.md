# The Seed SDK（Python）

`kernel/runtime/` 與 `scripts/` 的參考實作，拆成十一個各自獨立的套件（distribution），共用 `theseed` 命名空間（PEP 420：`src/theseed/` 底下沒有 `__init__.py`）。只依賴標準函式庫與 PyYAML，需要 Python 3.11+；唯一的選用依賴是 `theseed-nexus[sign]`（`cryptography`，Seed Nexus 的簽章與驗章，沒裝時這些路徑一律失敗並說明）。全部套件同一個版號（現在是 `0.1.0`）。

給 AI 代理（與人）的完整操作說明在 [`kernel/skills/the-seed-kernel/SKILL.md`](../../kernel/skills/the-seed-kernel/SKILL.md)（世界包格式、驗證訊息、回合引擎、模型設定、記憶與存檔、MCP、伺服器、貢獻規則；`tests/test_skill_docs.py` 對照程式檢查它）。

**目錄**

- [套件與模組](#套件與模組)
- [依賴方向](#依賴方向)
- [用法](#用法)
  - [記憶與存檔](#記憶與存檔)
  - [命令列](#命令列)
  - [請求標頭](#請求標頭)
  - [決策與向量模型](#決策與向量模型)
- [開發](#開發)

## 套件與模組

| 套件 | 模組 | 負責 |
| :--- | :--- | :--- |
| `theseed-core` | `theseed.core` | 共用型別（`Phase`、`Npc`、`Quest`、`Persona`、`Zone`）、錯誤型別、驗證預算（`ValidationLimits`）、文字安全（`visible_form`、`display_text`、`report_text`、`safe_line`、`dump_json`）、ID 規則、引擎請求的段落標記。不做任何 IO |
| `theseed-fs` | `theseed.fs` | 唯一會開檔的地方：`PackRoot`（根目錄只開一次，之後的讀檔、列目錄與檢查都從那個描述符逐層以 `O_NOFOLLOW` 往下走；`record_reads()` 記下讀過的每個檔案的 SHA-256）、`SaveRoot`（唯一可寫的根目錄：存檔，同樣釘住描述符，目錄 0700、檔案 0600，原子替換與附加寫入，拒符號連結與特殊檔；`mkdir` 獨佔建立新目錄、`publish` 獨佔建立新檔（名稱已被占用就失敗，連結也算占用），`read_private` 只在檔案與其目錄都只屬於目前使用者時才讀）、`Scratch`（私有暫存目錄）、報告的原子替換寫入、`read_named`（命令列上指名的檔案：有上限、只收一般檔案、不會卡在 FIFO）、`backend_name()`（`posix`；`windows`：根目錄以 handle 開啟一次，其下每一層都相對於上一層的 handle 開啟，任何 reparse point 一律拒收，名稱照 Windows 的規則檢查，建立的目錄與檔案只給目前使用者權限，`theseed/fs/_windows.py` 開頭寫明它留下的缺口；兩者都沒有的平台是 `fallback`） |
| `theseed-pack` | `theseed.pack` | 世界包：受限的 YAML 載入器、各格式的解析、跨檔案分析、`load_zone`／`validate_zone`／`audit` |
| `theseed-world` | `theseed.world` | 世界狀態：時鐘與週期、氣溫、天氣（同一個 seed 得到同樣的天氣）、旗標規則、登場、作息、地點；`snapshot()`／`restore()`（存檔與黃金測試用，只存引擎決定的東西，其餘都由它推得） |
| `theseed-llm` | `theseed.llm` | 模型能力契約，五種：`TextGeneration`、`Decision`（引擎列出候選的題目，答案不在候選內就是 error，狀態與題目合計 24 KB 上限；`score` 的候選是依序由低到高的等級，寫成 `[鍵, 說明]` 的有序清單，或依插入順序的物件）、`Embedding`、`Speech`／`CloneSpeech`、`Transcription`；每種都有 `Unconfigured*`（沒接就關掉該功能）與 `Fake*`（腳本化、可重現）；OpenAI 相容的 adapter（`OpenAICompatible`、`OpenAIEmbedding`、`OpenAISpeech`、`OpenAITranscription`）、`TextBackedDecision`、`DecisionHTTP`（`POST <base>/decide` 的介面）、`TypedQuestionsHTTP`（型別化問題的決策服務，送到設定的完整 URL）全部走同一個 HTTP client（`Endpoint`）；`ModelSet` 一次帶齊五種，可由設定檔建立 |
| `theseed-memory` | `theseed.memory` | NPC 記憶：事件（來源封閉集合：親眼所見〔只有引擎確認的事〕、敘事〔模型寫的場面，重要度最多 4，永不成為核心事實〕、有人說過、推論、作者設定）、召回（關鍵字 BM25 × 世界時間衰減 × 重要度；選填的向量與決策篩選）、日終整理（規則版；模型版只有介面）、Tier 政策；`InMemoryStore` 與 `SqliteStore`（存檔裡每位 NPC 一個目錄，VENDOR 的放在它的區域底下 `memory/zones/<zone_id>/<npc_id>/`，換個區域重開存檔也不會讀到別區的同名 NPC；每位 NPC 的事件編號來自它自己的計數檔 `next_id`，絕不從文字推算；`events.jsonl` 是唯一的依據；搜尋索引不在存檔裡，由帳本在記憶體中建出；每位 NPC 的變更都在它的鎖底下進行） |
| `theseed-session` | `theseed.session` | 回合引擎：規劃者 → 守門 → 敘事者 → 守門 → 提交；`Session.act()` 回傳 `TurnResult`（含 `world_snapshot`），`Session.preview()` 回傳一回合請求的預覽（不呼叫模型，與實際送出的差在哪裡見下）；給了記憶庫就記錄、召回、日終整理（規劃者從不看記憶，記憶出錯不擋回合）；`theseed.session.save` 是存檔格式 v1（`world.json`） |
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

session = Session(World(zone, seed=0), text_model)   # text_model：OpenAICompatible(base_url, model) 或任何 TextGeneration
result = session.act("我走到燈守塔下。")              # result.status、result.text、result.flags_set、result.notes、result.cause
```

作廢的回合不改變任何狀態，`result.cause` 說明原因：

- `"refused"` 是守門拒絕（旗標、登場、格式一直不對），玩家看到「本回合不符合世界規則，已作廢」。
- `"service"` 是最後一次嘗試連不上模型服務（HTTP 錯誤狀態、逾時、連線不能用），玩家看到「模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變」，換一個行動沒有用，稍後再試即可。

### 記憶與存檔

預設關閉，關閉時每個請求都和以前一樣。

```python
from theseed.llm import ModelSet, OpenAICompatible, TextBackedDecision
from theseed.memory import SqliteStore
from theseed.session.save import SaveGame

text = OpenAICompatible(base_url, model)
store = SqliteStore("saves/one")                       # saves/one/memory/<npc_id>/：core.md、events.jsonl、…
session = Session(World(zone), ModelSet(text=text, decision=TextBackedDecision(text)), memory=store)
session.act("小芮，燈籠線是哪裡被撞熄的？")             # 在場且會記憶的 NPC 記下這一回合；敘事者看得到他們召回的記憶
SaveGame(store.root).write(session, lock)              # saves/one/world.json（lock：PackRoot.record_reads() 的結果）
```

誰會記憶由 persona 的 `tier` 決定：

- 沒有 persona 就是 AMBIENT（不記）。
- VENDOR 只記在本區、區域重置就清空，不留核心印象（只有事件帳），存在 `memory/zones/<zone_id>/<npc_id>/`，所以區域沒寫 `zone_id`（`environment.yaml` 與 `README.md` 都沒有）時它不留任何記憶（每次讀寫都 `MemoryRuleError`，該回合只少這一位 NPC 的記憶並附註），絕不改存到同名夥伴用的 `memory/<npc_id>/`。
- QUEST_GIVER 不另記。
- COMPANION 與 WORLD_UNIQUE 另有核心印象。

玩家的每一句輸入都照原話記成「有人說過」（`玩家說：「…」`），整理時永遠不會變成 NPC 認定的事實。

世界存檔是記憶的提交點：每筆事件帶著記下它的回合，讀檔續玩（`SaveGame.resume`／`Session.resume`）、開始一個還沒有 `world.json` 的存檔（`SaveGame.start`，回到第 0 回合）或存檔寫入失敗（`SaveGame.write`）時，比存檔回合新的記憶都在各 NPC 的鎖內丟棄：

- 事件帳只留到存檔那一回合。
- 建立在被丟棄事件上的推論一起移除。
- 事件編號計數只增不減（不會重複發號）。
- 核心印象依剩下的事件帳用規則版重建，丟掉的內容先備份到 `consolidation.md`。

一天結束後的記憶整理在下一個回合或 `/wait` 開始時才做，也就是結束那一天的回合存檔之後，所以整理不會把已提交的事件併進一個存檔可能失敗的回合。

存檔也記下最後處理過的一天（`world.json` 的 `consolidated_day`）：在結束一天的回合或 `/wait` 之後停下、再讀檔續玩，那一天一樣在下一個回合或 `/wait` 開始時整理，與沒有停下的遊戲完全相同（沒有這個欄位的舊存檔，把世界當下的那一天當作已處理）。

`seed preview --memory` 顯示的就是續玩時會有的記憶（在記憶體裡算，不寫任何東西）。

### 還沒接上的部分

- **語音與聽寫**：`seed play` 的 `--speech-model`、`--speech-base-url`、`--transcription-model`、`--transcription-base-url`（以及 `--models` 裡的 `speech`／`transcription`）會照規則檢查、放進 `ModelSet`，但 `seed play` 還是純文字的，目前沒有任何流程呼叫它們；要用語音或聽寫，在程式裡從 `ModelSet.speech`／`ModelSet.transcription` 取用（`theseed.llm`）。用到的是決策與向量模型（記憶召回的第二條路線）。
- **試探的決策模型裁判**：`seed probe` 的裁判是文字生成模型（`TextGeneration`，與敘事者同一個端點，`--judge-model` 選模型）。設計上裁判也可以是決策模型（`Decision`），這個版本不提供，延到之後的版本（到時候一樣要守逐字引用的 evidence 規則）；決策模型目前只用在記憶召回的篩選。
- **區域重置**：`MemoryStore.reset_zone(zone_id)`（清空 VENDOR 在某個區域的記憶）只有 API。引擎還沒有跨區移動，`seed play` 不會呼叫它；區域之間怎麼移動等 RFC 定案後才接上。

### 命令列

```bash
seed validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
python -m theseed.cli validate kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir   # 同 seed
seed audit kernel/runtime/examples/mistweir --strict
seed preview kernel/runtime/examples/mistweir/zones/zone-001 --pack-root kernel/runtime/examples/mistweir
seed play <zone> --pack-root <pack> --base-url <url> --model <name>      # 金鑰只從 SEED_LLM_API_KEY 讀
seed play <zone> ... --user-agent my-game/1.0          # 換掉預設的 User-Agent（the-seed/<版號>）
seed play <zone> ... --header 'X-Example-Session={session}'   # 額外的請求標頭（可重複）；{session} 是這個 session 專用的 id
seed play <zone> ... --save saves/one                  # 每個動作後寫 world.json；目錄裡已有存檔就接著玩
seed play <zone> ... --memory saves/one                # 同上，另外記 NPC 記憶（--memory 就是同一個存檔目錄）
seed play <zone> ... --memory saves/one --decision-via-text   # 記憶召回用文字模型代答篩選；--models FILE 一次設定全部能力
seed play <zone> ... --memory saves/one --decision-endpoint <完整 URL> --decision-model <name>   # 篩選交給型別化問題的決策服務
seed play <zone> ... --save saves/one --accept-pack-change    # 世界包在存檔後改過：列出改了哪些檔，確認後才接著玩
seed preview <zone> ... --memory saves/one             # 這個存檔下一回合請求的預覽，含 NPC 的記憶區塊；只讀：不建目錄、不寫檔、不記錄、不整理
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

模型請求一律帶 `User-Agent: the-seed/<版號>`（現在是 `the-seed/0.1.0`），不用 HTTP 函式庫的預設值：有些服務會直接拒絕函式庫的預設值。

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
