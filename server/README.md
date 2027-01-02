# The Seed server（`seed-server`）

一個骨架：把 `theseed.mcp` 的工具以 **MCP over HTTP**（Streamable HTTP，回應一律是 `application/json`）提供給一個受信任的世界包根目錄。素材（`/assets`）先保留路由、回 `501`。遊玩 API（`/play`，RFC-0004）預設關閉、回 `501`；設定 `play.enabled` 後是多人共用世界（RFC-0003）的玩家 API，見下面的「遊玩 API」。SDK 不依賴這裡的任何東西；伺服器依賴 SDK（`theseed-core`、`theseed-fs`、`theseed-pack`、`theseed-world`、`theseed-llm`、`theseed-memory`、`theseed-session`、`theseed-mcp`），本身沒有第三方依賴。

**目錄**

- [傳輸層的決定](#傳輸層的決定自己寫不用官方-mcp-python-sdk)
- [執行](#執行)
- [路由](#路由)
- [認證與限制](#認證與限制)
- [已知限制](#已知限制)
- [Docker](#docker)
  - [掛載與啟動](#掛載與啟動)
  - [data 目錄權限](#data-目錄權限)
  - [停止](#停止)
  - [從主機檢查](#從主機檢查)
- [測試](#測試)

```text
server/
├── seed-server/          套件 theseed_server（指令 seed-server，或 python -m theseed_server）
│   ├── src/theseed_server/   app.py（路由、認證、限制）、settings.py、token.py
│   └── tests/test_server.py
├── Dockerfile  Dockerfile.dockerignore  compose.yaml  compose.erasure.yaml  compose.options.yaml  compose.env
├── requirements.txt  requirements-build.txt   映像建置時從 PyPI 拿的東西，以版本與 SHA-256 釘住
├── run_linux.sh  run_mac.sh  run_windows.ps1
├── tests/test_run_scripts.py     三支啟動腳本對假的 docker 的測試
└── README.md
```

## 傳輸層的決定：自己寫，不用官方 MCP Python SDK

照「既有方案優先」先查了官方的 MCP Python SDK（PyPI 的 `mcp`，2026-12-15 查的是 2.3.0 版）的 Streamable HTTP 伺服器，結論是不用，理由如下：

1. **授權沒有問題**：MIT。不是授權的問題。
2. **協定版本對不上**：它的握手版本是寫死在套件裡的清單（`2024-11-05`、`2025-03-26`、`2025-06-18`、`2025-11-25`），另外還有 `2026-07-28` 的無狀態信封與 `server/discover`；不認得的版本一律回它自己的最新版。我們的伺服器只說 `2025-11-25`、`2025-06-18`、`2025-03-26`，不認得的版本回 `2025-11-25`。用它就得接受它的版本集合，stdio 與 HTTP 會說兩套協定。
3. **JSON-RPC 層會被換掉**：它用自己的程式解析請求、組錯誤物件、處理 `initialize`，結果經 pydantic 模型重新序列化（`model_dump(by_alias=True, exclude_none=True)`）。我們 stdio 傳輸的行為（`2025-03-26` session 的批次請求、`2025-11-25` 錯誤回應省略無法得知的 `id`、每一則錯誤訊息）就不會保留，HTTP 與 stdio 對同一請求的回答也不可能逐位元組相同。它的 Streamable HTTP 會把一個 JSON 陣列當成格式錯誤回 400，所以 `2025-03-26` 的批次也不能用。
4. **依賴很重**：十幾個直接依賴（anyio、httpx2、jsonschema、mcp-types、opentelemetry-api、pydantic、pyjwt[crypto]、python-multipart、sse-starlette、starlette、typing-extensions、typing-inspection、uvicorn，Windows 上再加 pywin32），其中好幾個帶編譯過的擴充（pydantic-core、jsonschema 用到的 rpds-py、pyjwt[crypto] 用到的 cryptography）。為了一個骨架，這是很大的攻擊面與映像體積。

所以傳輸自己寫，但**協定一行都不另寫**：用標準庫的 `http.server.ThreadingHTTPServer`，每個 session 是 `theseed.mcp.stdio.SeedServer.over(tools)`，跑的是 stdio 傳輸同一段 JSON-RPC 程式。測試（`ParityTests`）用同一串請求分別走 stdio 與 HTTP，回答逐位元組比對。也沒有另外拉一個 ASGI 框架：骨架用不到，限制（大小、並行、逾時、連線數）都明寫在 `app.py` 裡，伺服器因此維持零第三方依賴。

## 執行

```bash
sdk/python/dev-install.sh && python -m pip install -e server/seed-server
seed-server --root kernel/runtime/examples/mistweir --data ./seed-data
# seed-server: made a new token in <data>/secrets/token (fingerprint 1a2b3c4d)
# seed-server: serving MCP at http://127.0.0.1:8765/mcp for the pack root …
```

- `--root`：受信任的世界包根目錄（只讀；啟動時開一次並釘住，與 `seed-mcp --root` 相同）。
- `--data`：唯一可寫的目錄（token 放在 `secrets/token`；之後的存檔放這裡）。經 `theseed.fs.SaveRoot` 寫入：目錄 0700、檔案 0600（Windows 上是只給目前使用者權限的 DACL），不經任何連結。
- `--checkout`：提供範本與規格的 the-seed checkout（不是從 checkout 安裝時必給，同 `seed-mcp --checkout`）。
- `--host`／`--port`：預設 `127.0.0.1:8765`。只在明確指定時才綁其他位址（容器裡是 `0.0.0.0`，由 compose 只發佈到主機的 `127.0.0.1`）。
- `--config FILE`：JSON 設定檔，鍵只能是 `host`、`port`、`max_body_bytes`、`max_concurrency`、`max_connections`、`request_timeout_seconds`、`read_timeout_seconds`、`max_sessions`、`session_idle_seconds`、`health_cache_seconds`、`health_timeout_seconds`、`allowed_origins`、`play`（遊玩 API 的設定物件，見下面）；其他鍵一律拒收。命令列選項優先於設定檔。
- `--models FILE`：遊玩 API 用的模型設定檔（格式同 `seed play --models`；金鑰只寫環境變數名稱）。沒給時，`--config-dir` 目錄裡有 `models.json` 就用它。
- `SIGTERM`、`SIGINT`、`SIGHUP`（Windows 是 Ctrl+Break）：不再接新請求，正在跑的跑完，結束碼 128 + 訊號編號。啟動失敗（根目錄不能用、token 檔壞了或不是私有的、設定不對）是 stderr 一行、結束碼 2。

## 路由

| 路由 | 認證 | 行為 |
| :--- | :--- | :--- |
| `POST /mcp` | 要 | JSON-RPC。`initialize` 成功時回 `Mcp-Session-Id`；其餘請求都要帶它（沒帶 400、不認得或已結束 404），帶了 `MCP-Protocol-Version` 就必須是這個 session 協商出來的版本（否則 400）。只有通知或回應時是 `202`。 |
| `DELETE /mcp` | 要 | 結束 `Mcp-Session-Id` 指名的 session。 |
| `GET /mcp` | 要 | `405`：本伺服器不開事件串流。 |
| `GET /health` | 不要 | 「這個伺服器能提供一個有效的世界包」：世界包根目錄以 strict 稽核通過才是 `200 ok`，否則 `503 fail`。根目錄裡一個區域都沒有也是 `fail`，這是刻意的：沒有任何東西可以提供。沒開 `play.enabled` 時，判斷和 `seed audit --strict` 完全相同。開了之後照共用世界來判斷，有兩項不同：把各區合起來看才走不通的地方，在沒有宣告 `shared_flags` 的世界包也算失敗（`seed audit` 只警告）；名稱含有還沒登場的人物的卡（`…who has a condition for appearing that this NPC does not wait for…`）在這裡是警告，不算失敗；玩家 API 啟動時也只在日誌記下兩張卡，照常提供。本文就這兩個字，不透露其他任何東西（只多一個 `Age` 標頭：那次稽核到現在的秒數）。結果最多每 `health_cache_seconds` 秒算一次，同時只算一次；稽核和其他請求一樣要佔一個並行名額（沒有空的就沿用上一次的結果），最多等 `health_timeout_seconds`（預設 5 秒），等不到就回上一次的結果，還沒有任何結果時是 `fail`。 |
| `GET /health/services` | 要 | 回合所用的外部服務最近好不好，只有數字：`{"decision": {"failing": false, "failed_in_a_row": 0, "seconds_since_answer": 12}}`。決策服務連續 5 次沒有答案時 `failing` 是 `true`，狀態碼變成 `503`，日誌也記一行；答出來就恢復，再記一行。沒設決策模型時是 `null`。沒有真的送出去的（供應商叫大家等）、玩家取消的，不算失敗。 |
| `/play`、`/assets` | 要 | `501`，一行說明：這兩組 API 還是開放中的 RFC。 |
| `/play/v1/*`（`play.enabled`） | 玩家 session cookie，不收 token | 遊玩 API，見「遊玩 API」。`/play` 其下不是端點的路徑：驗過憑證後 `404`。 |

## 認證與限制

### token

第一次啟動時產生（`secrets.token_urlsafe(32)`），先完整寫進一個暫存檔，再以「名稱還沒被占用才成立」的方式發布成 `<data>/secrets/token`（`SaveRoot.publish`：POSIX 是硬連結，Windows 是不取代任何東西的改名）：兩個伺服器同時在新的 data 目錄第一次啟動，只有一個的 token 成立，另一個讀回那一個。

之後每次啟動沿用，但只在它仍是私有的時候（`SaveRoot.read_private`）：

- POSIX 上 token 與 `secrets` 目錄都屬於伺服器的使用者、群組與其他人沒有任何權限（`mode & 077` 為 0）。
- Windows 上都屬於目前使用者，存取清單沒有讓你、`SYSTEM`、`Administrators` 以外的人讀取或修改的允許項目。

不是私有的就不啟動（結束碼 2），那一行說出哪裡不私有，以及這個 token 可能已經被別人讀過或換掉、不可以再用：刪掉出問題的那個——只是 token 檔不私有就刪 `<data>/secrets/token`，`secrets` 目錄本身不私有就刪掉整個目錄（只刪 token 還是會停在目錄）——下次啟動會重新產生一個私有的；它不會叫你把那個 token 改回私有後繼續用，也不印 token。

0.2.0 起 `<data>/secrets/` 裡不只 token：還有 `play_key`（`/play` 的 CSRF 金鑰，刪掉會自動重做）、啟用 `/play` 時的 `discord_client_secret`、`discord_bot_token` 與客服人格檔（`play.support.persona_file`）。只刪 token 時它們不受影響、照樣留著；刪掉整個目錄時它們會一起消失，要先把用得到的放回去（Discord 兩個也可以用環境變數給），而且目錄可能被別人讀過時，要到 Discord 重新產生 client secret 與 bot token。同一台主機上跑著 GM 後台的話，目錄重建後也要重啟後台（systemd 只擋住它啟動時的那個目錄）。

不私有的是 data 目錄本身時（不管 token 產生了沒有），一樣不啟動，那一行說的則是把 data 目錄改成只有伺服器的使用者能用（Linux／macOS 是屬於它、模式 0700，Windows 是只給它、`SYSTEM`、`Administrators` 的存取清單；啟動腳本的 `--protect-data`／`-ProtectData` 就是做這件事），改好再啟動：刪 `secrets` 幫不了它，私有的 token 會照常沿用。

- 檔案裡只有 token 本身（沒有換行），讀回時一個位元組都不修剪，所以檔案的 SHA-256 一定就是它的指紋；日誌與啟動腳本只顯示指紋的前 8 個十六進位字，從不顯示 token。
- token 前後有任何東西（換行、空白）或根本不是 token（32 到 256 個 `A-Z`、`a-z`、`0-9`、`_`、`-`）的檔案，伺服器一律不啟動；啟動腳本與 `check_server.py` 用同一條規則：只為這樣的檔案印出指紋（所以一定與伺服器日誌裡的相同），其他檔案什麼都不顯示，說要刪掉它、停掉伺服器再啟動（結束碼 1），`check_server.py` 則在送出任何請求之前就停下。
- 它們都只讀 token 一次（最多 257 個位元組），判斷、雜湊（或送出）的就是那一次讀到的位元組，從不再讀第二次。
- 而且讀的是檔案本身：伺服器起來之後，容器可能已經在 `secrets` 或 token 的位置放了別的東西（它可以寫那裡），所以 `secrets` 必須是目錄、token 必須是一般檔案，兩者都不可以是連結（Windows 上任何 reparse point 都不行），否則（指到主機上某個檔案的連結、FIFO、目錄）就是腳本的失敗，連結指到的東西一個位元組都不讀、不雜湊、不顯示也不送出，FIFO 也不會被打開。
- shell 腳本在看過的那個 `secrets` 目錄裡（裝置與 inode 核對過）、透過一個裝置與 inode 和看過的 token 相同的開啟檔案來讀，中途被換成連結也讀不到它（只有在看過與打開之間那一瞬間被換成 FIFO 時，讀取可能會停在那裡等，讀到的也只會是容器自己寫進去的東西）。
- Windows 版與 Windows 上的 `check_server.py` 透過 token 本身的一個 handle 讀（不跟隨 reparse point），它必須是檔案、不是 reparse point，最終路徑也必須就是 token 自己的。
- POSIX 上的 `check_server.py` 開 token 所在的目錄與 token 時都不跟隨連結，也不會卡在 FIFO 上。

請求以 `Authorization: Bearer <token>` 帶上，比對用固定時間的 `hmac.compare_digest`。換 token：刪掉檔案再重啟。

### Origin

帶 `Origin` 標頭的請求（瀏覽器發出的）除非該來源在 `allowed_origins` 裡，一律 `403`，防 DNS rebinding；所有路由都一樣（`/health` 也是），而且在其他檢查之前。

### 請求的邊界

一個請求到哪裡結束，從不含糊：標頭區塊在讀進來的時候就逐行檢查（在 email 式解析之前，也就是在路由與回答 `Expect: 100-continue` 之前）：

- 遊戲伺服器與後台都只收以 CRLF 結束的 HTTP/1.x 請求行、標頭行和最後空行；單獨 LF 或行內 CR 一律拒絕（伺服器 400、後台 403）。前置代理也要在重寫之前拒絕這些換行，否則後端看不到原始格式。
- 行內夾著 carriage return 是 `400 a header line holds a carriage return`。
- 不是標頭的一行（沒有冒號、冒號前有空白、第一行就是續行、名稱不是 token、值折行或含控制字元；第一行也一樣，解析器可能把它讀成 envelope）是 `400`。
- 一整塊標頭在檔案結尾結束、沒有那個空行是 `400 the header block ends at the end of the file, without its empty line`。
- 沒有寫 HTTP 版本的請求（HTTP/0.9 沒有標頭區塊）是 `400 a request must name its HTTP version`。
- 標頭區塊（請求行之後的每一行，含最後的空行）總共最多 64 KiB，讀到讓它超過的那一行就是 `431 the header block is larger than 65536 bytes`，超過的位元組一個都不讀（每一行再短、行數再少都一樣）。

以上都關閉連線。

- 帶任何 `Transfer-Encoding` 的一律 `411`。
- `Content-Length` 不只一個、或不是純 ASCII 數字（`+2`、`2_0`、全形或其他文字的數字都算）的一律 `400`。
- 會直接回答的無本文路由（`GET`／`HEAD /health`、`DELETE /mcp`）帶了本文就 `400`。

任何錯誤回答都關閉連線，所以沒讀的位元組不會被當成下一個請求。

`Expect: 100-continue` 只在真的要讀本文時才回答：分框、`Origin`、token、路由與方法、`Content-Type`、`Accept`、長度與大小都通過之後，而且確實有本文要送；在那之前被拒絕的請求直接拿到最後的回答，不會先收到 `100`。

### 請求限制與日誌

- **大小**：先看 `Content-Length`：沒有就 `411`，超過 `max_body_bytes`（預設 1 MiB，與 stdio 一行的上限相同）就 `413`，本文一個位元組都不讀。`Content-Type` 必須是 `application/json`（否則 `415`），`Accept` 必須允許 `application/json`（否則 `406`）。
- **並行**：同時處理的請求最多 `max_concurrency`（預設 4），再多就 `503` 加 `Retry-After`。一個請求的 JSON 只解碼一次，而且是在拿到名額的工作執行緒裡解碼、處理、再編碼成回答；沒有名額就直接回 `503`，什麼都不解。同一個 session 的請求一次只處理一個。
- **逾時**：處理超過 `request_timeout_seconds`（預設 30 秒）的請求回 `504` 加一則帶原 `id` 的 JSON-RPC 錯誤；那份工作會跑到結束（Python 的執行緒停不下來，工具本身各有預算），在那之前一直佔著它的並行名額。用戶端送完整個請求（請求行、標頭與本文）的時間上限是 `read_timeout_seconds`（預設 15 秒）：這是期限，不是兩個位元組之間的間隔，所以每隔一陣子送一個位元組的連線一樣會被切斷。
- **日誌**：每個請求只記用戶端位址、方法、路由（`/mcp`、`/health`、`/play`、`/assets` 或 `(other)`）與狀態碼（`/play` 的請求另記它的 `X-Request-Id`），從不記原本送來的請求目標——查詢字串或路徑裡可能有誤放的 token。
  - 處理請求時出了意料外的錯（程式的錯，不是它自己的拒絕）：還沒開始回答就回 `500 internal error: the request could not be answered`，已經開始回答就直接關閉連線，伺服器照常服務；日誌只寫一行，說路由與例外的型別，從不印 traceback，也不印例外的訊息（兩者都可能引用到請求的內容），stderr 也不會有別的東西。
  - 工具或方法在 JSON-RPC 裡出錯，回答和 stdio 傳輸完全一樣（`-32603` 加例外的型別），但不像 stdio 那樣把 traceback 寫到 stderr（這裡的 stderr 就是伺服器的日誌），只記一行 `a JSON-RPC call failed: <型別>`。
- **連線與 session**：同時最多 `max_connections` 條連線（多的直接關閉）與 `max_sessions` 個 session（閒置超過 `session_idle_seconds` 的會被結束）。

## 遊玩 API（`/play/v1`，RFC-0004）

預設關閉。`server.json` 的 `play` 物件設 `"enabled": true` 才開；關著時 `/play` 跟以前一樣要 token、回 `501`。開了以後：

- **單一程序、一個共用世界。** 世界包就是 `--root`，共用世界的存檔在 `<data>/play/world/`（RFC-0003 的 `world.json`、`players/`、`memory/`）。`<data>/play/server.lock` 讓同一個 data 目錄只能有一個伺服器（第二個啟動時拒絕）。區域順序是 zone id 排序，起始區域是最前的開放區域（見換區）。世界時鐘由伺服器每 `world_clock_seconds`（預設 60）推進 `world_clock_minutes`（預設 1）分鐘。
- **讓世界的一天短於現實的一天**：例如 `world_clock_seconds: 55`、`world_clock_minutes: 5`，一天約是現實 4.4 小時。只改這兩個，NPC 的記憶與天氣也會跟著變快，所以一起設：
  - `memory_half_life_days: 6`、`memory_consolidate_days: 5`：記憶約 26 小時減半，和 1:1 的時鐘差不多。
  - `weather_minutes: 180`、`weather_stay_percent: 30`：天氣約現實 33 分鐘才可能換一次，十次裡有三次維持原樣。
  - 時鐘一次推進 5 分鐘，短於 5 分鐘的時段可能整個被跳過。啟動時日誌列出是哪一區的哪個時段（`the clock may pass over these phases of …`）；請作者把它加長，或把一次推進的分鐘調小。
  - 四個都不寫進存檔，隨時可以改，重啟生效。不寫就是原本的行為（`1`、`1`、`30`、`0`）。
  - 引擎告訴敘事者的「大約多久後是下午」會換算成玩家的時間。玩家寫「等到天黑」時，請求會附上每個時段還要多久；時間不會因此跳過去。
  - 作息、報時與事件都照世界的分鐘走，會跟著變快：每 60 分鐘一響的鐘，現實約 11 分鐘響一次；`minutes: 1440` 的階段，現實 4.4 小時就結束。要多密、多長，由世界包的作者照世界的一天來寫。
- **啟動必檢**：`play.enabled` 為 `true` 時，下列任何一項不成立就拒絕啟動，`cannot start` 那一行指出是哪個鍵：`allowed_origins` 不是空的（空的話玩家的 `POST`、`DELETE` 全是 `403`）；`play.auth.*` 齊備、Discord 的兩個祕密讀得到（訊息不含值）；`play.max_streams` 小於 `max_connections`；`play.zone_queue_max` 不超過 999。
- **登入**：`GET /play/v1/auth/login` 轉到 Discord（授權碼＋PKCE，scope 只有 `identify`），回呼 `/play/v1/auth/callback` 檢查成員資格後發 `__Host-seed_play` cookie（`HttpOnly`、`Secure`、`SameSite=Strict`），伺服器只存它的 SHA-256。跨站轉址回來時部分瀏覽器會送 `Origin: null`：只有這兩個 `GET` 把「只有一個、值正好是 `null`」的 `Origin` 當作沒有（防偽造靠 `state`、它的 cookie 綁定與 PKCE）；其他路由、其他方法、其他值或兩個 `Origin` 標頭仍是 `403`。同一位址最多 8 個未完成的登入，全部最多 1024 個（滿了先淘汰筆數最多的那個位址）；Discord 沒有接受的 code 一分鐘內同一位址滿 10 個，那一分鐘內這個位址不再送出。全部位址合計只看 Discord 自己說忙的回應（`429`、`5xx`）：一分鐘內滿 30 個就都不送；亂試 code 再多，也只擋住自己的位址。成員資格每 `member_recheck_seconds`（預設 6 小時）由背景重檢一次，同時最多向 Discord 查 4 位玩家，最久沒查的先查；玩家的請求本身不會去問 Discord（登入除外）。到期超過 10 秒還沒有結果時，這位玩家的請求最多等 3 秒，仍沒有結果就回 `503 server_busy`（登出不受影響），查到之後照常。Discord 回報失敗時沿用上次的結果到下一個間隔，連續 4 次失敗，或距離上次確認他還是成員已滿 4 個間隔，就結束他的 session，要重新登入；伺服器關著的時間也算。所以離開 Discord 伺服器的人，最多再用一個間隔加 10 秒；Discord 一直查不到時，最多四個間隔加 10 秒。每位玩家最多保留 10 個 session，再登入時最久沒用的那個失效。登入可以帶 `return_to`（`GET /play/v1/auth/login?return_to=%2Fscenes%2Fharbor%2F`）：解碼一次之後與 `play.auth.return_paths` 的某一項整串相同才採用，成功後轉到那一項；沒帶、帶兩個、不在清單裡都當作沒帶，回呼的 `state` 無效、過期或與 cookie 不符時，轉回 `post_login_path`。通過這項檢查後，即使登入失敗，也轉到選定的 `return_to`（沒有才用 `post_login_path`）。失敗時在目標網址加上 `login_error=…`。採用的值與 `state` 一起留在伺服器，不進任何網址或 cookie，回呼的參數不能改它。回呼不清除綁定 cookie（5 分鐘自然到期）：它可能已屬於同一個瀏覽器較新的一次登入。cookie 的 `POST`／`PUT`／`DELETE` 要帶 `Origin`（在 `allowed_origins` 裡）與 `X-Seed-CSRF`（`GET /play/v1/session` 給的 `csrf`）。被移出 Discord 伺服器的玩家，舊 session 的請求一律 `403 not_member`，只有 `POST /play/v1/auth/logout` 例外：他拿不到 `csrf`，所以只要求 `Origin` 在清單內，回 `204`、刪掉那筆紀錄並清掉 cookie，之後同一個 cookie 是 `401`。登出（不論哪一種）寫不進 `sessions.json` 時，session 立刻失效、cookie 照樣清掉，但回 `503 logged_out_unsaved` 而不是成功：伺服器每秒重寫一次、停機時再寫一次，只有在寫成之前就當掉，重啟後那個 session 才會恢復。
- **伺服器收得了什麼（`accepts`）**：`GET /play/v1/session` 的 `session.accepts` 列出舊版伺服器會回 `400` 的選填欄位：`turn_zone`（送出回合時的 `zone`）、`consent_version`（回答同意時的 `version`）與 `travel_from`（換區時的 `from_zone`：人已經不在那一區就不換，`409 zone_changed`），以及設定場景後的 `turn_staging`。客戶端看到才送；沒有 `accepts` 就是舊版，都不要送。之後可能再加，不認得的略過。
- **檢視標記（`X-Seed-View`）**：`GET /play/v1/session` 的 `session` 與每個 `me` 物件都有不透明的 `view`，由這次登入與目前的角色推得（沒有角色也有值；伺服器重啟不變）。客戶端之後每個請求與串流都帶 `X-Seed-View`；只有登入的兩個導覽與取得它的 `GET /session` 不必帶。伺服器驗過憑證與成員資格之後、做其他任何事之前比對，不論路徑：不符或帶了兩個就是 `409 view_changed`，不給資料、不受理變更、不扣額度，也不帶 `RateLimit-*`。寫入在真正寫的地方再比對一次，讀取在送出之前再比對一次，所以請求途中重建角色也一樣。重新登入、換帳號、建立或重建角色都會讓它改變：客戶端收到 `view_changed` 之後從 `GET /session` 重新開始。自己建立角色也會改變它，所以 `POST /play/v1/character` 的 `201` 本文是 `{"character": …, "view": …}`，`view` 就是建立之後的值，之後改用它（其他回應裡的角色物件沒有 `view`）。不帶標頭的請求照舊。它不是憑證，不能代替 cookie 或 `X-Seed-CSRF`，也不進日誌與模型輸入。反向代理要原樣轉發這個標頭；為了讓漏掉它的情況看得出來，比對過之後的每一個回應（含 `409`、其他錯誤與串流）都帶 `X-Seed-View-Checked: 1`。帶了 `X-Seed-View` 而 `2xx` 的回應沒有它，就是沒有比對過（標頭在路上掉了，或是不認得它的舊伺服器）：客戶端當作沒有受到保護。`HEAD`、`OPTIONS`（一律 `405`）與沒有通過憑證或成員檢查的請求不帶它。
- **回合**：每區一條佇列、不同區並行，獨立的執行池（`max_running_turns`，不佔 `/mcp` 的名額）。同一區預設一次一個；大家常聚在同一區時，把 `zone_running_max` 調大（連同 `max_running_turns`），兩人撞在一起時後到的那個自動重跑一次。空位先給等了 20 秒以上的人（依先後），再給正在執行的回合最少的那一區。調大之前先確認模型服務能同時回應這麼多請求。整回合驗證並提交之後，串流（SSE）才送敘事。新回合先寫進回合紀錄才進佇列、回 `202`；寫不進去時沒有這個回合（不排隊、額度退還、`client_turn_id` 不留下），回 `503 server_busy`（帶 `Retry-After`），用同一個 `client_turn_id` 重送即可。本文可以帶 `zone`（頁面顯示的區域 id）：新的回合與玩家當下的區域不符時（別的裝置換了區）回 `409 zone_changed`，同樣什麼都不留下；已受理的回合重送時不看 `zone`。回合的結果（提交或作廢的完整紀錄）先寫進回合紀錄，寫入成功之後 `GET` 與串流才看得到；寫不進去（例如磁碟滿）時回合維持 `running`、每秒重試，期間這位玩家不能送新回合（`409 turn_in_progress`），其他人與同區的佇列照常，伺服器重啟則依紀錄與提交標記判定。所以已送出的結果重啟後不變。在那之前，`/me` 也維持這個回合之前的樣子（`state_version`、旗標、開場），寫入成功後才變成回合 `state` 說的那一份；啟動或重開世界時恢復的回合，以及還沒寫成的更正（作廢改為提交），也一樣。更正還沒寫成時，這位玩家的新回合與換區先試著把它寫進去，寫不成就回 `503 server_busy`；作廢之後已經換過區的，`/me` 在寫成之前也回 `503 server_busy`。更正寫成之前，保留期清理跳過這位玩家的這筆紀錄與對話，`delete-actions` 先試著把它寫進去，寫不成就什麼都不刪、回報 `delete_incomplete`（步驟 `correction`）。取消、逾時與伺服器停止都在提交前、世界鎖之內判定，作廢的回合不寫入任何東西。放行時回合紀錄先寫下共用世界給的提交標記，連同這次提交要寫入的玩家狀態（位置、任務、旗標與加一後的 `state_version`）；重新啟動時以世界是否持有這個標記判定：有就是 `committed`（敘事從玩家的對話歷史讀回，`state` 是紀錄裡的那一份，玩家之後換過區也不變；舊版寫的紀錄沒有這一份，改讀目前的玩家層），沒有就作廢（記有標記的是 `internal`，沒有標記的是 `server_restarted`）。提交檢查在回合期限前 `min(10, turn_timeout_seconds/4)` 秒，留給存檔；模型呼叫再早這段時間的三成結束（預設 90 秒的回合，模型到第 77 秒為止，提交檢查到第 80 秒），重寫逾時的回合才來得及用前一份提交。存檔超過回合期限時（存檔無法中途停下）：回合不作廢，改帶 `commit_unknown`、不可取消，並離開執行池讓別區繼續；同區的下一回合等世界存完（世界一次只寫一區的一個回合），存檔回來後照世界的結果結束；存檔回來卻無法判定（`CommitUnknown`）時也一樣離開「存檔中」，世界照常重開。這段期間被放進執行池的別區回合要等世界鎖，它的回合期限從真正進入世界時才開始算，不會因為等別人的存檔而逾時作廢。停機會等所有進行中的存檔、進行中的換區（與營運端的移動、重設、刪除），以及保留期清理正在寫的玩家檔（這些都會寫世界的玩家檔）結束，才關閉世界、放開 data 目錄的鎖，正在重新開啟世界時也等它開完（最多 120 秒；還沒結束就保持鎖到程序結束，由下次啟動依世界的提交標記判定、修補換區意圖）；停機開始後新的換區與客服訊息回 `503 server_busy`，清理也不再寫。最後一次寫入之後，取消與重試都不再改回合紀錄（取消回 `503 server_busy`），留給下次啟動判定，額度那時才退還。容器的停止寬限是 130 秒（見「停止」）。
- **回合物件**：每個狀態都帶 `client_turn_id`（當初送出的原字串），回答遺失時用它認出自己的回合。送出的值必須是標準寫法的 UUID：8-4-4-4-12 共 36 個字元，大小寫都收（比對時不分大小寫）；沒有連字號、`urn:uuid:`、大括號等其他寫法不建立新回合：先正規化找這位玩家 24 小時內的紀錄（舊版收過這些寫法，升級前送出、回答遺失的會原樣重送），找到就回那一筆（行動不同是 `409 idempotency_conflict`），找不到才是 `400 bad_request`。升級前的紀錄只存了正規化的值（小寫、有連字號），`client_turn_id` 回的就是那個值。`committed` 的回合另有 `passages`（`GET`、清單、重送的 `200` 與串流的 `committed` 都有）：`[{"kind": "narration", "text": …}, {"kind": "line", "name": 說話者的顯示名稱, "text": …}]`，由引擎組字時記下的位置切出，不含「你可以：…」那一段，也不給 NPC 的 id；`narration` 仍是全文，不變。
  - **保存**：敘事只存一份，另存段落結構（類別、名稱、起訖位置、本文長度）與兩個 SHA-256，在提交檢查時與提交標記一起寫入（那時不含任何敘事文字）。全文與雜湊不符時 `narration` 是空字串、`passages` 是 `null`：從頭連的串流送 `started` 與 `committed`，後者的敘事是空字串、`passages` 是 `null`；已經收到段落、帶著 `Last-Event-ID` 再接的串流，在它之後沒有新事件，就那樣結束，客戶端改用 `GET` 取回，並換掉已經收到的片段；玩家對話裡的副本以區域與提交標記認出，雜湊只驗文字，認不出是哪一回合的就不給任何模型；只有結構不符時 `passages` 是 `null`；升級前的紀錄一律是 `null`。
  - **恢復與更正**：從玩家的對話歷史讀回的敘事也要符合雜湊。不符或找不到時回合仍是 `committed`，敘事是空字串，而且對話歷史裡的那一份與它留下的最後一段敘事從此不進任何遊戲模型的輸入（以雜湊記在 `turns/<玩家>.json` 的 `withheld`，玩家檔與 `previous` 裡都沒有之後才拿掉）。
  - **大小**：一個回合之後可能寫下的最大紀錄超過回合紀錄檔上限的一半（512 KiB）時，提交檢查拒絕，回合作廢為 `internal`。所以最新的結果與進行中的回合一定同時放得下，不會被裁掉；更舊的結果在檔案滿時從最舊的開始丟，可能早於筆數與天數的期限。
- **見過的 NPC（`GET /play/v1/npcs`）**：`{"zone": …, "npcs": [{"name": …}]}`，只列玩家目前所在的區域，依名稱排序，不能指定別區。列出的是「見過」而且現在能登場（`appears_when` 對這位玩家成立，也還沒被 `until_flags` 結束）的人；見過＝在這一區已提交的回合裡對他說過話，而且仍叫那時的名字。旁白提到、玩家喊名字、別人的台詞提到都不算。作者在 NPC 卡寫 `publicly_known: true` 的人不必見過就會列出。見過的紀錄在共用世界玩家檔的 `met_npcs`，與回合一起提交、一起回退；玩家要求刪除資料（`delete-actions`）時保留，所以名單在刪除之後不變（只有區域、id 與名稱，沒有說過的話），`reset` 才會清掉；升級前見過的人下次開口才列入。名單不進任何模型輸入，也不寫日誌。
- **玩家所在區域的時刻（`GET /play/v1/world` 的 `here`）**：`{"zone", "period", "weather", "ahead"}`，在公開摘要 `world` 旁邊，與它由同一個世界時刻推得；`weather` 沒有天氣表時是 `null`。`ahead` 列出接下來的時段與大約還要幾分鐘（玩家的時間），時鐘停止時是空的。沒有角色時 `here` 是 `null`；`/me` 會回 `503` 時省略 `here`，`world` 照常。`world` 物件不變，客服讀到的仍只有它。
- **還沒發布的回合**：`/me`、`/npcs`、`here` 與客服讀到的玩家狀態都由同一份玩家層組成，不會比回合結果更早透露。世界旗標不在此限，成立就算。角色重置做到一半時，前兩者一律 `503 server_busy`，不是 `404 no_character`。
- **模型服務的步調**：供應商回 `429`（或帶 `Retry-After` 的 `503`）時，全部回合一起照它說的時間等（最多 120 秒；文字、`decision`、`embedding` 三個服務各記各的，召回用的嵌入被擋不會擋住旗標檢查），之後 10 分鐘每分鐘最多送出先前的八成，但不低於 20 次；日誌記一行。執行中的回合等到執行逾時也輪不到時作廢（`provider_busy`）：拿到第一次敘事前（含重做規劃）只受每日退還上限約束，不占每小時退還次數；只是在等重寫的，照一般作廢算。客服排在回合後面，輪到時才重新讀玩家的資料，等待期間刪除的內容不會送出。全站因此停住的時間不算進排隊逾時。知道供應商每分鐘收幾次時，設 `play.model_calls_per_minute`（一回合約 2 次；建議留一成），就不會撞到。最少 20：一回合要兩次，低於這個數，同時的幾個回合加上重寫與客服會互相等到逾時；被拒後自動放慢的下限也是 20。規劃、敘事、內建客服與 `decision` 的 `via: text` 都算在一起；自己寫的客服、以及自己指到同一家供應商的其他服務，伺服器看不出來，不算。
- **模型呼叫的上限**：取消或逾時的回合，它的模型呼叫會在背景跑到上游回應為止。回合的模型呼叫包括文字模型，以及 NPC 記憶召回用的 decision 與 embedding（`models.json` 有設時；`decision` 走 `via: text` 也一樣），三者共用同一個上限、同一個回合期限。不論限流開不開，全伺服器同時對上游的回合模型呼叫最多 `model_call_factor`（預設 2）×`max_running_turns` 個（每個一條執行緒）；都被佔住時新回合回 `503 server_busy`（`details.reason` 為 `full`），已在跑的回合等空位直到它的期限。玩家取消後可以馬上再送一次：他留下的呼叫只有一個，而且全伺服器還留得下 `max_running_turns` 個名額給執行中的回合時才受理；否則是 `503 server_busy`，`details.reason` 為 `last_turn`（RFC-0004 §2.6）。`model_call_factor` 設 1 就沒有這個餘裕，一律等上一個呼叫回來。被放棄的呼叫最久佔著名額到模型設定的傳輸逾時（文字模型預設 600 秒），所以建議把 `models.json` 各能力的 `timeout` 設成接近回合期限（例如 90～120 秒）。
- **旗標成立前的檢查（`play.check_flags`，選用，預設關）**：旗標成立了就收不回來，規劃者偶爾會拿清單上別的旗標頂替。開了之後，規劃者提出旗標、而且規則都允許時，再問一題是非題：玩家這一回合是不是明顯還沒做到（`models.json` 的 `decision`；沒設時拒絕啟動）。很有把握還沒做到、逾時或連不上時，這一回合不成立旗標，回合照走、不作廢、不重做規劃，敘事會寫成「還沒完成」，玩家可以再做一次。沒有提旗標的回合不多問。檢查看得到的只有條件（作者沒寫 `trigger` 時，是有這個旗標的整個任務，最多 3,600 字）、前兩回合與玩家這一句。任務寫得太少、沒辦法判斷的旗標不檢查，照原本的規則成立；啟動時日誌每區列一次：`play.check_flags does not look at N flags of zone …`。連不上時要等 `decision` 的 `timeout`，建議設 10 秒。供應商叫大家等的時候，檢查會等到能問為止，最多用掉這個回合剩下時間的一半。沒辦法確認時，玩家會看到「這一步還沒算數，請再做一次。」（回合物件的 `unconfirmed`，不說是哪一件事）。**開了之後也檢查敘事**：旗標沒有成立、話裡點名附近的對手卻沒有開打、或像在買賣卻沒有成交時，敘事寫好後再問一題「有沒有寫成已經做到」。寫成做到就重寫一次；還是一樣，或問不到，就照常提交並附一句（旗標是引擎寫在敘事下面的「這件事還沒有完成。」，之後的回合與檢查也讀得到；交易是「這回合沒有買賣」；對手是引擎寫的「牠還好好的」）。只有這三種回合多問，日誌記 `a turn was written again: told_done` 或 `a turn may tell as done what was not, and says so`。決策服務一直壞著，任務就推不動，所以**開了這個設定就要監看 `GET /health/services`**。監看到 `503` 時要通知人，**不要重啟伺服器**：重啟修不好別人的服務，還會打斷所有玩家。
- **戰鬥（世界包的 `foes.json`）**：玩家寫「攻擊」加上對手的名字就開打，之後每一句是一回合：攻擊、重擊、防守、逃跑，身上有能回血的東西（`items.yaml` 的 `heals`）時還可以喝。血量、傷害與輸贏由引擎算，骰子由存檔裡的種子決定，取消或重送結果相同。
  - **誰寫文字**：模型只寫開打、轉折（第一次破掉大招、任一方剩一半、剩四分之一）與結束，一場三到五次；其餘由引擎馬上寫。`play.fight_written`：`turns`（預設）、`ends`（只有頭尾）、`none`（全部由引擎寫）。
  - **不佔別人的位子**：戰鬥回合不排隊、不佔執行名額。沒有人在排隊、名額有空、全站戰鬥這一分鐘還沒用滿 `play.fight_texts_per_minute`（預設 10）、供應商也沒有回 429 時才請模型，最多等 15 秒；否則由引擎寫，戰鬥照常進行。供應商慢的時候也一樣：玩家上一次的呼叫還沒回來，或戰鬥已經佔了模型呼叫上限的一半，就由引擎寫。
  - **次數**：請了模型的回合才算進每日次數（超過 15 秒才回來的、回到一半斷掉的也算，那次呼叫照樣要錢；連不上或被拒絕的不算）。次數用完還是能打，由引擎寫。每人每分鐘最多 60 個戰鬥回合，全站同時最多 8 個，超過回 `503 server_busy`，一秒後再送。
  - **之後的提示**：引擎寫的中間回合不進後續的請求。開打與結束那兩回合會（就算是引擎寫的，玩家那一句也在內）：這是刻意的，不然下一回合的模型不知道打過這一場。客服看得到的是玩家自己的回合紀錄，包含每一回合。
  - **紀錄**：引擎寫的戰鬥回合不寫用量檔，也不進世界的事件紀錄（那裡只留最新的一千筆，是大家共用的）；玩家自己的回合紀錄照常。
  - **一次一招**：否定、問句、改口、連招、敵人的動作、指定不在場或不同的對手、缺少指名的武器，都請玩家重說，不算回合。戰前「牠」只指唯一在場的敵人，戰中只指目前對手。「揮劍」這類通稱有一把就用，沒有照平常出手，多把就再問。沒有對手設定的區域仍走一般故事。
  - 戰鬥中 `/me` 多一個 `fight`：`{"foe", "level", "round", "hp", "hp_max", "foes", "foe_hp_max", "coming", "moves"}`（`foes` 是每一隻剩下的血量，`coming` 是看得到的預兆，對手站不穩時為 `null`）。沒有在打就沒有這個欄位。戰鬥回合的 `state` 也帶 `fight`（那一回合之後的樣子，打完是 `null`），其他回合沒有。
  - 受傷、身上有能回血的東西且已可再喝時，`moves` 與 `suggestions` 多第五個，例如 `喝回復藥水（剩 2 瓶）`，照原樣送出就是喝；整句就是「喝〈名字〉」才算（可以有「我」與「一瓶」），句子裡還有別的就不喝。喝掉的那一瓶和那一回合同一次寫入：作廢、取消或重送都不會多喝。
  - 不明確的戰鬥指令回 `422 fight_move`（`error.details.moves` 附可選的行動），沒受傷還要喝是 `422 fight_unhurt`，身上沒有那種藥是 `422 fight_no_drink`，世界包替那種藥寫了 `wait`（隔幾回合）而還沒到是 `422 fight_drink_wait`（那幾回合 `moves` 也沒有喝這一項），都不算回合、不扣次數，也不扣藥；沒在打的時候，句子裡有身上那種藥的名字又有喝、灌、吞、飲，引擎就直接說不用喝，藥不扣（那一句的其他事也不做，會請玩家再寫一次）；戰鬥中 `POST /travel` 回 `409 in_fight`，營運者的 `move` 不受限，會讓那一場直接結束。
  - **退版或還帳前先確認換包已完成**：若 `<data>/play/world/pack-change/` 還有 `.change` 或其他檔案，`keep_bags.py` 的所有操作都會停止，不會改檔。不要刪除復原紀錄；先用換包時的程式與世界包重新開服完成復原，再停機、備份並重跑。
  - **退回已有戰鬥、但不認得喝藥等待欄位或只接受整數的版本**（如 `f536f45` 或 `b216c83`）：停機、備份後，在**新版**執行 `python3 server/keep_bags.py before-wait DATA`（`DATA` 是啟動時的 `--data` 目錄）。這只移除當前和前一回合的 `fight.drink_at`，保留戰鬥與背包。舊版改按戰鬥紀錄判定等待時間，已清除的紀錄無法復原。不用執行 `aside` 或 `back`。
  - **退回沒有戰鬥與背包的舊版**（`497e7bf`，保留進度）：先停伺服器、備份 `<data>`，做兩件事再啟動舊版（世界包有 `foes.json`、`items.yaml` 或 `trades.yaml` 時，舊版**第一次**啟動要加 `--accept-pack-change`：它不認得這些檔，會說世界包改過；`newcomer.carries` 寫了數量的包它不收，要連世界包一起換回；`DATA` 是啟動時 `--data` 的那個目錄）。(1) 從 `server.json` 的 `play` 拿掉 `fight_written`、`fight_texts_per_minute`、`hunts`、`loop`、`presence`（有寫的才拿掉；只改成關閉也不行，舊版不認得這些鍵就不啟動）。(2) 用**新版**的 checkout 執行：

    ```bash
    python3 server/keep_bags.py aside DATA         # 收好 20 個人的錢和東西或重送標記（kept-bags.json）…
    ```

    每個人的錢和東西、各區賣掉幾件，連同一天內送過的回合編號（只有雜湊，`sent`），收進 `<data>/play/kept-bags.json`（沒有伺服器會讀它），打到一半的那一場當作沒打；旗標、對話與其他都不變。伺服器還開著時它不動手，Windows 也一樣；查不出來也不動手。沒有背包的角色也會收起仍有效的 `sent` 和相關回合標記。沒有帳、沒有有效標記也沒有戰鬥紀錄要清理時，`aside` 不改檔。
  - **退回更早、連 `living` 也不認得的 `79d87bf`**：同樣先停機、完整備份，在**新版**改用 `python3 server/keep_bags.py aside-79d87bf DATA`（不要再跑 `aside`）。換回該版可用的世界包與設定，保留相同的區域 id；除了上述五個鍵，`play` 也不能有 `zone_running_max`、`model_calls_per_minute`、`memory_half_life_days`、`memory_consolidate_days`、`weather_minutes`、`weather_stay_percent`、`check_flags`、`scenes_file`。換包第一次啟動要加 `--accept-pack-change`。這個操作連世界、玩家和前一回合的其他 `living` 進度（例如天氣、事件、聽過的鐘聲）也收起來，沒有背包也一樣；戰鬥仍取消。即使只剩戰鬥，也會保留有效的重送標記，包含回合檔裡還沒淘汰的編號雜湊。回來用同一份新版工具跑 `back`，接回暫存的進度，保留舊版遊玩累積的回合、旗標和對話。
  - **回合檔損毀**：收帳或還帳時若 `play/turns/<玩家 id>.json` 或重送標記 `sent` 讀不出來，工具會指出檔案並以非零狀態停止。不要開服、刪檔或改用別種操作；由備份修復後重跑同一指令。還帳中斷時 `kept-bags.json` 不會歸檔，已還的進度不會重複發放。
  - **再升級回來**：停掉舊版、備份，換回程式、設定與世界包，**啟動之前**執行 `python3 server/keep_bags.py back DATA`。每個人拿回收起來的那一份，保留期內重送退版前已處理的回合編號不會再扣錢或重打一次（純戰鬥、沒有背包也一樣）；在舊版上做到一半的任務還要用到的東西照補，錢不補（那幾天做完的任務，獎勵的錢和東西沒有）。重置過角色的人從新人開始；全部的人都重置過也照跑，各區賣掉的件數要接回來。`world/players/` 列不出來時它停下來說明，什麼都不改。忘了跑，新版會拒絕啟動並說要跑哪一行；決定不要那份帳時，把檔刪掉，每個人從新人帶的東西重新開始。中途停掉可以再跑一次，兩個方向都是。接完之後那一份不刪，改名成 `kept-bags-<日期>-<時間>-<亂數>.json` 留在同一個目錄，沒有伺服器會讀它；確定沒問題之後和備份一起刪掉。這幾個檔裡有玩家的 id 與數目：有人要求重置角色時，他那一筆也要刪。
  - **只關掉買賣與戰鬥，不退程式**：換回沒有 `items.yaml`、`trades.yaml`、`foes.json` 的世界包（一次世界包變更，要 `--accept-pack-change`；`newcomer.carries` 也要是文字）。每個人的帳留在存檔裡，只是不顯示；打到一半的那一場結束。換回有這些檔的包，帳就回來。
- **3D 場景裡打贏拿東西（`play.hunts`，選用，預設關）**：場景自己的即時打鬥不是回合，伺服器不看過程；打贏時照世界包的 `trades.yaml` 給一次東西，不問模型、不算回合、不扣每日次數。
  - **打得到誰**：這一區現在有的對手（時段與旗標和文字版同一套），而且 `foe` 的那筆交易寫了 **`daily`**。沒寫 `daily` 的不給：網頁說打贏了，伺服器無從查證，每天的上限就是造假能拿到的最多。打贏會成立旗標的（`wins`）、一次來好幾隻的（`count`）、血多到九分鐘內不可能打死的，只能在文字版打。
  - **上限和文字版合算**：同一筆交易同一個 `daily`，兩邊打的加在一起。
  - 開著時 `/me` 多一個 `hunts`：`[{"foe", "hp", "strike", "through", "left"}]`，依序是名字、牠的血、招式倍率的基數、牠打過來有幾成打得到人（%，扣掉護具）、今天還能拿幾次。`strike` 是 1 倍時砍掉多少，等於文字版「攻擊」不擲骰的一下；場景的每一招是它的幾倍，由場景自己定（可以小於 1，例如連續揮的普攻是一半）。武器與護具照背包，和文字版同一條公式，不擲骰。沒有 `foes.json` 的區沒有這個欄位。
  - `POST /play/v1/hunts` `{"foe": 名字}`：打起來了。`201 {"hunt": {"id", "foe"}}`，十分鐘內有效；同時最多三張，再多就作廢最舊的。`422 no_such_foe`、`409 hunt_enough`（今天拿滿了）、`409 in_fight`（文字版還在打）；一分鐘最多 30 張。
  - `POST /play/v1/hunts/{id}/won`：打倒了，沒有本文。`200 {"hunt": {"id", "foe", "got", "left"?}, "me"}`：`got` 是拿到的東西（空的：這一張領之前，今天的已經拿滿），`left` 是背包放不下的。重送回同一個答案，不會多給。比最快打得死的時間還早（以一秒打出 4 倍 `strike` 估），或離上一次領不到 3 秒，回 `409 hunt_too_soon` 與 `retry_after`，晚點送同一張就會過。領過的從領的時候起記十分鐘。過期、不是自己的、伺服器重開過，回 `404 hunt_gone`。
  - **寫檔失敗、一時不知道寫進去了沒**：回 `503 server_busy`，單子留著；檔案讀得回來的那一刻，就知道是給過了還是沒寫成，之後送同一張會照實回答，不會多給。客戶端送過 `won` 又沒聽到結果時，遇到 `hunt_gone` **不可以再開一張新的補領**（可能已經給過），重讀 `/me` 就好。
  - 單子只在記憶體。東西和換區一樣，一次寫進玩家的檔，存檔格式沒有變。關著時沒有這兩個路徑（`404 not_found`），`/me`、模型請求與存檔都和以前逐位元組相同。
- **3D 場景裡喝藥、休息、學過的事（`play.loop`，選用，預設關）**：場景自己的血不進伺服器；伺服器只管背包裡真的那一瓶、旅店住過沒有、這個角色學過什麼。不問模型、不算回合。
  - 開著時 `/me` 多一個 `loop`：`{"potion": {"name", "left", "heals"}, "hand", "rest": {"npc", "zone", "left", "night"}, "learned": [...]}`。`potion` 是身上第一種能回血的（都沒有就是世界包的第一種，`left` 0；世界包沒有就是 `null`）；`hand` 是手上那一把的名字（空手是 `""`，世界包沒有武器是 `null`）；`rest` 是上次在誰那裡過夜、效果還剩幾分鐘（真實時間，0 是沒了，沒住過是 `null`）、是哪一晚（`night`，一個代號）。
  - `POST /play/v1/drinks` `{"id": …}`：喝完了，扣一瓶。`id` 由頁面自己出，每一瓶一個（8～64 個英文、數字、`-`）。`200 {"me"}`。回應標頭 `X-Seed-Heals` 是這一瓶的回復點數（舊收據沒有），重送仍回同一筆，不取下一瓶的值。扣的那一瓶和這個 `id` 在同一次寫入裡記進玩家的檔，所以同一個 `id` 再送（答案掉了、寫檔結果一時不明、伺服器重開過）都不會再扣；記一小時。`409 no_drink`：沒有了。`409 in_fight`：文字版正在打。`409 turn_in_progress`：正在寫一回合，那時玩家的檔歸那一回合，寫完之後同一個 `id` 再送就會扣。
  - `POST /play/v1/fell` `{"night": …}`：倒下了，那一晚的效果結束；之後又住的是另一晚，不受影響，送幾次都一樣。文字版打輸也一樣結束。
  - `POST /play/v1/learned` `{"what": 代號}`：這個角色學會了，記在 `players.json` 的角色裡，換裝置也在，重置角色就沒了。代號由場景定，1～24 個小寫英文、數字、`-`、`_`，最多 24 個（`422 too_many`）。開關打開之前就有的角色是 `["lessons", "before"]`：全部學過、以前就在。
  - 這三個合起來每人每分鐘 40 次。`play.presence` 也開著時，附近的人看得到手上那一把（每一拍的 `h`，只在第一次與換掉時說名字）。
  - 旅店過夜就是 `trades.yaml` 裡寫了 `rests` 的交易，只記「上次什麼時候住的、那天第幾次」（背包原有的每日次數）；提早結束的那一晚與喝過的 `id` 記在背包的 `once` 裡，存檔格式沒有變；開過再關、退回不認得這個設定的版本，存檔都讀得到（先從 `server.json` 拿掉 `loop`，世界包也要換回沒有 `wait`、`rests`、`one_in`、`first` 的）。關著時沒有這三個路徑（`404 not_found`），`/me` 與相遇的訊息不變。**世界包的新欄位跟著世界包走，不看這個開關**：`wait`、`one_in`、`once` 寫了就有效；用沒有這些欄位的世界包，`/me`、模型請求與存檔和以前逐位元組相同。
- **NPC 記憶的等級（`play.npc_memory_tier`，選用）**：NPC 記不記得玩家，由世界包的人格檔（`personas/`）寫的 `tier` 決定；沒有人格檔的 NPC 是 `AMBIENT`，什麼都不記。這個設定給沒有人格檔的 NPC 一個部署預設：`COMPANION`（跨區記得，有核心印象）或 `VENDOR`（只在自己的區域記得，沒有核心印象）；不寫就照原本的規則。有人格檔的 NPC 一律照人格檔，它出現的每一區都一樣，即使另一區沒有放人格檔；這一點與有沒有設定無關，所以拿掉設定不會讓世界開不起來。兩區的人格檔等級不同時拒絕啟動。`VENDOR` 的記憶屬於一個區域，所以同一個 `npc_id` 出現在兩區時拒絕啟動並指出是哪個 NPC、哪兩區（改用 `COMPANION`，或在世界包給它人格檔或不同的 id）。這個設定只影響這個伺服器的共用世界；單機 `seed play --memory` 沒有這個設定，但人格檔同樣適用於每一區。
  - **開啟與關閉**：等級不寫進存檔，已有的世界可以隨時開或關（重新啟動生效）；開啟之前的回合不會補記。關掉之後，已經記下的內容留在 `world/memory/`，不再讀取、整理或新增；玩家的 `delete-actions` 照樣刪得到，整理紀錄照樣 30 天到期。再開啟就接著用。`COMPANION` 與 `VENDOR` 存放的位置不同，互換之後讀不到換之前的內容（不會刪除，換回來就讀得到）。
  - **用量**：每位在場而且記得事情的 NPC，讓敘事請求多帶他的核心印象與最多 5 則記憶；`models.json` 設了 `embedding` 時，每回合另有約 1 次嵌入呼叫（在場幾位都一起問，最多 2 次；世界在途中改變而重跑時再 1 次），設了 `decision` 時每位約 1 次。一回合最多比對 127 筆（在場幾位合計，向量越長越少），其餘只用關鍵字找。伺服器重啟後向量要重算，第一次遇到時用滿那 2 次，整個伺服器的第一次可能是 3 次。不設這兩個能力就只用關鍵字召回，沒有額外的呼叫。
- **規劃與敘事分開設定**：`models.json` 的 `text.extra_body_by_call` 可以只對一種請求加欄位：`turn_plan`（規劃）、`turn`（敘事）、`support_reply`（客服）、`decision`（`via: text` 時）。例如 `{"turn": {"thinking": {"type": "disabled"}}}` 讓敘事不先思考；欄位怎麼寫要看模型服務。沒寫的請求和以前完全相同。改完要重啟。退回時拿掉這個鍵再重啟；換回較早的程式之前也要先拿掉，否則會因為不認得而無法啟動。
- **模型服務不收溫度或格式限制時**：回 400 而且每句都作廢，就在 `models.json` 的 `text` 加 `"temperature": null`（不送溫度）、`"schema_limits": false`（「最多幾個」改寫成說明文字；超過的引擎照樣擋）。換回較早的程式之前要先拿掉。
- **串流事件**：事件不另存，是回合紀錄當下的樣子，id 依事件種類固定（排隊中從 1 起，位置或等待時間每改變一次加一，`started` 是 1001，`commit_unknown` 是 1002，作廢 `voided` 是 1003，提交時敘事段從 1003 起、`committed` 接在後面；作廢後更正為提交的回合另有 `corrected` 1004，敘事從 1005 起），所以 id 只增不減、重啟後也一樣；不帶 `Last-Event-ID` 時先送目前狀態。登出、營運端撤銷 session 時串流結束；被移出 Discord 伺服器的玩家，已開的串流仍會送到該回合結束。
- **提交狀態未知**：共用世界寫世界檔失敗又讀不回時（`CommitUnknown`），那個回合維持 `running`，回合物件帶 `commit_unknown`、串流送 `commit_unknown` 事件（「提交狀態未知」），不會當成提交，也不會當成作廢。伺服器停止派工（新回合與會改世界的請求回 `503 server_busy`，讀取照常），讓進行中的回合結束（世界會拒絕它們，作廢為 `internal`），關閉世界實例後從磁碟重開（讀不到就每 5 秒再試）；重開後以世界的提交標記判定那個回合：有就是 `committed`，沒有就作廢為 `internal`。記有提交標記的回合（已通過提交檢查）因其他原因沒有得到世界的「已提交」時（存檔失敗、中斷訊號、寫入後才出錯），只依世界判定：世界標記需要重開（`needs_reopen`）就照上面處理並立刻重開；世界持有標記就是 `committed`；要作廢（一律 `internal`，不會是逾時或重啟）必須先從磁碟讀到 `world.json`、確認它不持有標記，讀不到就同樣維持 `commit_unknown` 並重開。啟動與每次重開時，紀錄為作廢、但世界持有其提交標記的回合會更正為 `committed`，並告訴客戶端：回合物件帶 `corrected: {code, message}`，串流在曾送出的 `voided`（1003）之後送 `corrected` 事件（1004），敘事從 1005 起。
- **世界包變更**：開啟共用世界時帶入世界包的鎖。世界包在存檔之後改過，伺服器拒絕啟動並列出變更的檔案；營運者確認後用 `seed-server --accept-pack-change` 啟動一次（啟動時就寫入新的鎖）。新版不再宣告的旗標（刪掉、改名，或共用旗標改了 `owner` 時舊 `owner` 區的那一份）在這次啟動移除並寫回：世界旗標逐一寫進日誌（排在變更的檔案之前），玩家的旗標只寫人數與區域；已移除的旗標不會因為換回舊世界包而回來，所以接受前先備份 `<data>`。開啟時世界回報的事（接受的變更、回捲的記憶）寫進日誌，每行清成可列印的單行、最多 20 行。永遠無法解鎖的旗標或永遠不會登場的 NPC（前置條件同時需要互斥對的兩端，區內或跨區）是世界包的錯誤，伺服器拒絕啟動並指出它；部署前先跑 `seed audit --strict`。前置條件分析用完工作量預算時的警告寫進日誌，不擋啟動。
- **建議行動與開場**：提交的回合帶 `suggestions`（敘事者同一次生成的 `choices`，就是敘事最後「你可以：」列出的那些；過濾：單行、最多 40 字、最多 5 個；第五個只有戰鬥中帶著能回血的東西時才有）。選項逐條判定：在沒有魔法的區域寫了魔法的選項，以及不能用的選項（空白、佔位文字如 `...`、`x`、欄位名稱，或把整段敘事寫成選項），從敘事與 `suggestions` 拿掉，回合照常提交；只有敘事者給的選項去掉不能用的之後不到 2 個時，才在同一回合的嘗試次數內要求重寫；最後一次仍不到 2 個而敘事正文沒有問題時照常提交，`suggestions` 只有剩下的那 1 個或是 `[]`，敘事裡也不列「你可以：」，日誌記一行 `a turn was committed short of choices: bad_output_choices (<附了幾個> offered, turn …, request …, zone …)`。守門對整段文字的判定（魔法、與上一回合幾乎相同）只看敘事正文與對白，不含「你可以」這個標題與選項：連續幾回合給了相同的選項，不會讓回合作廢或重寫；敘事正文違規才作廢或重寫。敘事正文是空白、佔位文字、混進輸出格式的欄位，或整段換了書寫系統（引擎要求繁體中文，卻是整段簡體、夾韓文或整句日文）時，同樣在嘗試次數內要求重寫，最後一次仍然如此才作廢（`rule_violation`，額度退回）。只是漏進幾個簡體字時不重寫：一定是簡體、又只對應一個繁體字的，由程式換掉（`theseed.session.hanzi`）；可能是好幾個字的（發／髮）不猜，作者、玩家與人名本來就這樣寫的不動。換了幾個字記在回合紀錄的 `mended_chars`，沒有換就沒有這個鍵。`/me.opening` 在角色第一次所在的區域、以及每次換區之後出現，內容是區域名、README 的引言、該區的任務標題與建議（世界包資料，不呼叫模型）。引言只取第一個 `## ` 之前的第一段引用（`> …`，不含帶連結的作者說明），而且要是單獨一段普通文字（可以有粗體），裡面有 HTML、連結或連結定義（`[字](網址)`、`[字][註]`）、清單、註解或程式碼區塊就整段不用，也不找下一段，稽核會說是哪一段、為什麼；沒有就是空字串；標題含有還不能對這位玩家登場的 NPC 的 id、名稱或別名時不列，他能登場之後才列；任務還在等某個旗標時也不列標題：`prerequisites` 裡整條就是一個旗標（本區任務宣告的旗標 id，或世界包共用的 `<zone_id>/<flag>`），或它自己的每個旗標都需要別的任務的旗標；那個旗標對這位玩家成立之後就會列出。用文字寫的條件（「抵達第二層」「建議等級」「完成報到」）不影響，照樣列。順序是區域 README 的 `opening_quests` 列的在前，再來是主線，其餘照檔名；這位玩家已經沒有事可做的任務（每個旗標都成立，或被成立的旗標排除）不列。`/me.quests` 與回合的 `state.quests` 是玩家層自己的任務；共用世界的玩家層目前沒有任務狀態，所以是空陣列，區域的任務只在開場列出，該區第一個回合提交後變 `null`（回合還在進行或作廢時仍顯示）。
- **背包**：世界包有 `items.yaml` 時，`/me.bag` 給錢與東西（`{"money", "currency", "items": [{"name", "count", "unit", "about"}]}`，只有名稱，沒有代號）；有成交的回合帶 `trade`（`{"gave", "got"}`，引擎寫的字；任務或打贏給的東西帶不下時多一個 `left`，頁面寫「背包滿了，〈東西〉沒有拿。」）；話裡或敘事裡像在買賣、其實沒有成交的回合帶 `"no_trade": true`，頁面寫「這回合沒有買賣，背包沒有變。」。世界包開始記帳，或之後才替任務加上交易時，做到一半的玩家會補上任務還要用到的東西，下一個提交的回合帶 `made_up`（例如 `剛出爐的麵包 2 條`）；每一筆交易只補一次。沒有 `items.yaml` 時都沒有。**和戰鬥一起用時**：一回合不是打就是買賣，寫了「攻擊」加上對手的那一句就是打，那一回合不成交；戰鬥中也不能買賣。手上的武器是背包裡的（那一句提到哪一把就是哪一把，沒提就用最強的），武器寫的數字加在每一擊上。打贏時，對手留下的東西和那一場的結束寫在同一次存檔裡，所以重送、取消、當機都只會拿到一次；回合的 `trade` 只有 `got`。戰鬥回合不會有 `no_trade`。**重送不會做第二次**：在記帳或有對手的世界裡，回合紀錄因為筆數、檔案大小或 `delete-actions` 被清掉之後，一天內用同一個 `client_turn_id` 再送是 `409 turn_gone`（「這一句已經處理過，紀錄已清掉。」），不論那一回合成交、打鬥、只是看看或作廢。玩家的回合檔多一個鍵 `sent`：每個編號只留 SHA-256 的一部分（16 個字元），照送出的那個小時放在一起，沒有玩家寫的字；滿一天就刪（最多多留一小時）。每筆 16 位元組：每日上限 200 回合時約 3 KB（戰鬥回合不受每日上限，一直打要五個半小時才會到下面的上限）；上限 20,000 筆是 320 KB，整個回合檔仍在 1 MB 以內。已知限制：只有對手、沒有記帳的世界，把對手從包裡拿掉、這段期間刪掉某位玩家的資料、一天內又放回來，他重送之前的戰鬥回合會再打一次（沒有錢或東西會重複）。滿了不擠掉舊的，改成請玩家晚點再送（`429 rate_limited`）。沒有 `items.yaml` 也沒有 `foes.json` 的世界不留這份，照舊只比對還在的紀錄。沒有任何請求能增減它。
- **換區**：`/me.travel` 列出去過的區域與「去過的最後一區之後的下一個開放區域」（開放＝不在 `play.travel.closed_zones` 裡；預設全部開放，列了包裡沒有的區域或全部關閉時拒絕啟動），以及 `play.travel.open_zones` 裡**直達的區**：任何有角色的玩家都能直接去，不用先走完前面的（列了包裡沒有的或已關閉的區域時拒絕啟動）。超前自己進度的那幾項帶 `"direct": true`，其他項沒有這個欄位；和目前所在的區相鄰的（兩區之中有一區的 README 用 `near` 寫了另一區）帶 `"near": true`，客戶端先列這些，其他收在「更遠的地方」，不影響能不能去；直達過的區算去過、可以再去，但不算進度，不會解開它後面的區，照自己的順序走到那裡再進去一次才算；前面還有關閉的區時，直達的區也不會變成下一區；所以前面有關閉的區時，把下一個開放區列入直達，會讓它後面的區暫時走不到。要解除時，先開放前面的區，再把後面的區移出 `open_zones`。移出 `open_zones` 只擋還沒去過的人；要把去過的人也擋下，就再列入 `closed_zones`（自己走到過的仍可回去，人在裡面的可以離開）。旗標、開場的任務標題與 NPC 登場照玩家自己的旗標與目前的世界判斷，直達不改變規則；**直達的玩家也能成立該區的 `world` 旗標，對所有人生效而且不能撤回**，不希望這樣的旗標要有 `requires_flags`（啟動時會記一行，說直達的區裡有幾個沒有條件的）。營運端的 `move` 可以把玩家放到任何區域，而且算進度。每位玩家每分鐘最多換區 10 次（不論限流開不開，`429 rate_limited`）。換區（含營運端的 `move`）讓 `state_version` 加一，它是回合提交數加換區次數，不等於回合數；換區後才收到的舊回合結果版本較小。`flags` 每項是 `{"id", "zone"}`，不同區的同名私有旗標是兩項。所在區域、去過的區域、待顯示的開場與 `state_version` 都在共用世界的玩家檔（`<data>/play/world/players/<玩家>.json`），換區只寫這一個檔、一次改完，所以在哪裡停機都不會只改到一半；回合提交時在同一次寫入裡清掉該區的開場。寫入失敗時讀回玩家檔判定：已經換好就是完成，沒有換就回 `503 server_busy`（重送即可）；讀不回來也回 `503 server_busy`，在讀回成功之前，這位玩家的回合、換區與 `/me` 都是 `503 server_busy`，其他玩家不受影響。舊版把這些記在 `players.json`，第一次啟動時搬進玩家檔（見「升級」）。`POST /play/v1/travel`（`{"zone_id": ...}`，要 CSRF）成功回 `{"me": …}`，回合進行中 `409 turn_in_progress`，保留期清理正在寫他的玩家檔時 `503 server_busy`（重送即可；營運端的 `move`、`reset`、`delete-actions` 也一樣），不在清單裡 `422 invalid_destination`。換區不是回合，不經模型。
- **公告**：只讀已提交的世界層（存檔失敗的回合不會留下公告），依事件序號接續（世界只留最新的事件）。文字是「〈區域〉：「〈任務標題〉」有了新的進展」（旗標是單調的，沒有撤回的公告），找不到任務、任務沒有標題、或同名的幾個區域的任務標題不一致時是「〈區域〉發生了變化」，不寫旗標 id、不寫玩家。公告給所有人看，包括還沒到那一區的人，所以標題會透露後面的內容時也只寫「〈區域〉發生了變化」：任務還要等某個旗標，或標題含有登場條件的 NPC 的 id、名稱或別名。開場卡用同一個判斷，差別只在它看的是這位玩家實際持有的旗標。`highlights` 相同。以前存下的公告不改寫，讀出來時照現在的世界包判斷；`play admin notice` 發的公告照原文。最多保留 1000 則。
- **客服**：`GET /play/v1/support/messages/{message_id}` 讀單一訊息（`{"message": …}`，串流斷掉時可改用它輪詢，建議間隔不短於 2 秒）；別人的或不存在的訊息一律 `404 message_not_found`，回應相同；它與清單一樣計入讀取額度並帶 `RateLimit-*`。設定 `play.support.persona_file` 且有文字模型時，內建客服用模型回答：輸入只有人格檔、這位玩家的資料（自己的狀態、回合、世界公開摘要與公告）與他自己先前的客服對話；沒有工具、沒有其他玩家。回覆不檢查其他玩家的名字，照原樣給：客服的輸入裡沒有其他玩家的資料，所以回覆裡出現的名字不是提問者自己寫的，就是剛好與某個角色名相同的詞；遮蔽它等於回答「有這個玩家」。最多 2000 字。新訊息寫不進紀錄時沒有這則訊息（額度退還），回 `503 server_busy`，重送即可。每位玩家同時只有一則等待回覆（`409 message_in_progress`），全伺服器同時最多 8 則；180 秒沒回覆就作廢。沒設人格檔或沒有模型時 `503 support_unavailable`。**人格檔對玩家不是祕密**：它整份放進模型的系統提示，玩家可以誘導模型複述，所以不要放憑證、內部網址或不想公開的資訊。`GET /play/v1/session` 的 `support` 是 `{"available": bool, "display_name": str}`：`available` 表示客服是否開放（有人格檔且有文字模型），`display_name` 是顯示名稱（`play.support.display_name`）。
- **資料蒐集同意（選用，RFC-0004 §2.18）**：預設關閉（`play.consent.enabled`）。關著時一切照舊：`/me` 沒有 `consent` 欄位，`PUT /play/v1/me/consent` 不是路由（`404 not_found`，跟不存在的路徑一樣）。開了以後，`/me.consent` 是 `{"state": "unanswered"|"granted"|"declined", "version": 玩家回答的版本或 null, "current_version": play.consent.version, "question": …, "notice": …}`；玩家回答的版本不是目前版本時（改版後）`state` 是 `unanswered`，要重問，舊的回答不算數。`PUT /play/v1/me/consent`（`{"collect": true|false}`，要 CSRF；`true` 需要角色，否則 `404 no_character`；可以再帶 `version`：玩家讀到的那一版，也就是畫面上的 `current_version`，和目前的不同時回 `409 consent_changed`，什麼都不記，重新讀 `/me` 再問一次；不帶就當成回答目前的版本）記下最後一次的選擇、版本與時間（`players.json` 每位玩家的 `consent`：`null`／沒有這個鍵＝未回答，或 `{"collect", "version", "at"}`），回新的 `{"me": …}`；撤回就是再送 `false`。同意是玩家的，不是角色的，所以 `false` 沒有角色也收：這時（或角色在途中被重置）回 `{"me": null, "consent": …}`，`consent` 的內容和 `/me.consent` 相同。每位玩家每分鐘最多 20 次（不論限流開不開，`429 rate_limited`）；寫不進去時什麼都不改（`503 server_busy`）。只有明確同意才算：拒絕、未回答、回答的是舊版，都不收。營運端 `seed-server play admin --data DATA consenting` 列出目前可以收資料的玩家 id（最後一次對目前版本回答「同意」；關閉時一個也不列），給整理下一輪資料時過濾用；安全事件紀錄與模型用量紀錄不代表同意。設了 `play.erasure_log` 時，撤回（先前同意、現在送 `false`）先記一行 `withdraw` 再寫 `players.json`，記不進去就不改並回 `500 consent_incomplete`（再送一次即可）；手動回退後 `--after-restore` 把備份裡仍是同意的撤回者改回不同意。
- **紀錄**：`<data>/play/` 底下的 `players.json`（玩家 id 對照表）、`sessions.json`（只有雜湊）、`turns/`（每人最多 300 筆、1 MiB，超過丟最舊的已結束紀錄，最新一筆結果除外；被丟掉的已提交回合只留區域、時間與一個計數，不含文字，讓那一區的對話照 `action_retention_days` 保存，每區最多 32 筆，到期、刪除資料與重置時一併清掉；敘事只存一份）、`support/`（每人最多 200 則、512 KiB）、`announcements.json`、`state.json`（暫停狀態），啟用限流時另有 `quota.json`（每日次數，以及已扣、結果還沒確定的回合與訊息 id；扣額寫入後就當掉，或退還寫不進去時，下次啟動依回合與客服紀錄補回，只補一次；刪除資料與重置不退額度）。啟動時損毀（不是 JSON、超過 4 MiB，或缺少欄位）的玩家紀錄會移到 `quarantine/`（檔名帶移入時間與來源 `turns`／`support`），伺服器照常啟動；讀到時只先記下，世界存檔的回退核對通過之後才移動，核對不過而拒絕啟動時檔案留在原處。每次移入記一行日誌（紀錄種類、代碼、錯誤型別，不寫玩家）：代碼 `set_aside`，或 `unchecked`（回合紀錄讀不了，而世界持有這位玩家的提交標記，所以這次啟動沒有核對他），後者的人數在啟動完成時另記一行；損毀的檔案移不進 `quarantine/` 時拒絕啟動（留在原處會被玩家的下一個回合蓋掉）；系統讀不到的檔案（權限、磁碟錯誤）不算損毀，不會移動：重試 3 次仍讀不到就拒絕啟動，什麼都不改。這兩種訊息都不寫玩家，寫的是目錄與依檔名排序的第幾個，例如「file 3 of 12, by name, in <data>/play/turns」，用 `ls <data>/play/turns | grep '^p_' | sed -n 3p` 找到它；保留期清理（讀不到 `quarantine/` 時記一行日誌，下次再試）會刪掉移入超過該類保存期（回合紀錄 `action_retention_days`、客服 `support_retention_days`；舊檔名沒有來源的取兩者較短者）的副本，其他檔名的檔不動。回合紀錄超過 `action_retention_days`、客服對話超過 `support_retention_days`（預設 30 天）整筆刪除；NPC 記憶的整理紀錄（`consolidation.md` 的改前備份，可能含玩家原話）每一筆從寫入起 30 天刪除，`action_retention_days` 設得更短時照它，NPC 仍記得的事件不動；日終整理時讀不了或寫不進去的記憶組會跳過、維持原樣，下次整理再試，每位 NPC 記一行日誌（NPC id、組數或「全部」、錯誤類型，不寫是哪位玩家的）；共用世界玩家層裡的對話歷史、規劃歷史與各區的最後一段敘事也依回合時間清除（玩家還在別區玩，舊區的敘事照樣到期；回滾副本依它自己那些回合的時間清除，玩家隔很久回到舊區時，副本裡舊區的舊敘事也會到期）。規劃歷史保留幾則，依共用世界回報每個回合加了幾則（`TurnResult.planner_added`）計算，不看歷史長度（歷史存滿 32 回合後長度不再增加）。有排隊中或進行中回合的玩家，這次清理整個略過，下一輪再清；清理正在寫某位玩家時，他新送出的回合先等這次寫入完成才進入世界（不會因此作廢），所以剛提交的回合不會被清掉。`players.json` 等全伺服器的檔案查看或讀取失敗時同樣重試後拒絕啟動，不會當成不存在。世界目錄的 `world.json` 不見、但有玩家的回合紀錄是已提交時（不論有沒有提交標記），也在建立新世界之前拒絕啟動（把同一時間的世界存檔與 `<data>` 一起放回）。世界存檔打不開而拒絕啟動時，訊息同樣不寫玩家的 id 或名稱：玩家檔寫成「file 2 of 12, by name, in players/」，用 `LC_ALL=C ls <data>/play/world/players | sed -n 2p` 找到它；`world.json` 的提交標記寫成「commits: entry 2 of 12, by player id」，用 `jq -r '.commits | keys[1]' <data>/play/world/world.json` 找到是哪位（`keys` 從 0 算起）。`players.json` 的玩家紀錄缺欄位，或 `state.json`、`announcements.json`、`quota.json` 形狀不對時拒絕啟動（一行 `cannot start` 說明是哪個檔）；`sessions.json` 裡不合格的 session 直接丟掉（那位玩家重新登入）。
- **其他玩家**：靠輸入隔離：一個回合或一則客服訊息的模型請求裡，沒有其他玩家的名稱、行動、敘事、對話與記憶（RFC-0003 §2.3）。台詞的說話者只能是本回合登場的 NPC，由程式檢查；敘事規則另外要求：玩家提到、但不在場的人，此刻就是不在場，對任何名字都一樣，不說那是不是某位玩家。伺服器**不拿玩家的名字去比對**行動、敘事或建議行動：名字常常就是平常的字詞，比對會讓無辜的回合作廢；取名的人可以挑一個別人一定會寫到的詞來害人；而「有沒有被擋」本身就告訴別人這是不是玩家的名字。所以玩家在自己的行動裡寫了別人的名字時，他自己的故事裡可能會出現那個名字，那是他自己寫的字，不是別人的資料。
  - 不能用的角色名（`422 invalid_name`，`reserved`）：NPC 的 id、名稱與別名；`GM`、`Admin`、`System`；`play.reserved_names`。整個名字相同才算（不分大小寫與全形半形），名字裡含有這些字不算。世界包的任務、引言與地名不在內，否則「這個名字不能用」會透露還沒公開的文字。既有的角色不受之後新增的保留名影響。
- **常開的上限**（不論限流開不開，計數在記憶體，重啟歸零）：沒有角色的玩家建立角色失敗（`invalid_name`、`name_taken`）每小時最多 20 次，之後到最早那一筆滿一小時前回 `429 rate_limited`（帶 `Retry-After`；成功建立不計；前一個角色的重置中斷、還沒做完時回 `503 server_busy`，重置做完後重試即可，也不計）；這限制以 `name_taken` 探測其他玩家名字的速度（RFC-0004 §2.4）。每位玩家每小時最多 60 個作廢的回合（`play.voided_turns_per_hour`），限制模型費用；伺服器重啟時的作廢不算；回合執行期間模型服務完全沒有回應任何人時（馬上失敗，或一直不回而逾時、玩家等了 30 秒以上才取消）也不算；之後更正為已提交的也不算。達到上限時，送出回合回 `429 rate_limited`（帶 `Retry-After`）。啟用限流時，回合退還按原扣額日計，每位玩家每天最多退 `play.rate_limits.turns_per_day` 次，重啟不重置。排隊中取消或第一次敘事前的 `provider_busy` 只受這個上限約束；執行中取消不退。其他不是玩家造成的作廢會退還次數，每人每小時最多退 10 次（`play.refunds_per_hour`），之後照扣，包括模型服務中斷時的作廢。客服訊息失敗用同樣的兩個每小時上限，另外計算；伺服器重啟時還沒回覆的訊息標為失敗、退還次數，不計入失敗的上限。
- **限流（選用）**：session 有效的請求一律放行，只有驗證失敗才依位址計數（IPv6 以 /64 計）。讀取在進來時就先扣、被拒才退回；回合與客服路由的每個回應（包括錯誤）都帶 `RateLimit-*`，只有 `409 view_changed` 與 `HEAD`、`OPTIONS`（一律 `405`，不看憑證與檢視標記）不帶。

### 營運操作：`seed-server play admin`

```bash
seed-server play admin --data DATA players                       # 玩家 id、Discord id、角色名
seed-server play admin --data DATA consenting                    # 同意蒐集資料的玩家 id（目前版本；唯讀）
seed-server play admin --data DATA unfinished                    # 還沒做完的刪除、重置與建角（唯讀；確認沒有才是結束碼 0）
seed-server play admin --data DATA notice "今晚十點維護"
seed-server play admin --data DATA pause                         # 新回合、移動與建立角色 503 world_paused；重啟後仍暫停
seed-server play admin --data DATA resume
seed-server play admin --data DATA world                         # 今天是第幾天、各區的時段與天氣、進行中的事件（唯讀）
seed-server play admin --data DATA event-start still-water       # 現在就開始世界包裡的一個事件
seed-server play admin --data DATA event-stop                    # 停掉進行中的事件：進入收尾那一段；沒有收尾、或已經在收尾，就當場結束
seed-server play admin --data DATA weather zone-a +1 still_clear # 指定某一天的天氣：日數、today 或 +N；最後給 - 就收回
seed-server play admin --data DATA move name:阿石 zone-b
seed-server play admin --data DATA reset discord:123456789       # 刪角色與回合紀錄，玩家可重建；不刪客服對話
seed-server play admin --data DATA revoke-sessions p_0123456789abcdef0123
seed-server play admin --data DATA delete-actions name:阿石      # 玩家要求刪除資料
```

玩家可以用 `p_<id>`、`discord:<Discord user id>` 或 `name:<角色名>` 指定。指令以檔案交給 `<data>/play/admin/inbox/`，持有該 data 目錄的伺服器在一秒內執行並回覆（`--wait` 秒內等不到回 3，預設 300 秒）。`reset` 與 `delete-actions` 會先等那位玩家進行中的回合結束（預設的逾時設定下最久 220 秒），所以在自己的執行緒上一次執行一個；`pause` 等其他指令不必排在它們後面，但同一位玩家的指令照送出的順序執行。停機時，等待中的那一個會放開，還沒開始的回覆「not started」，都要在重新啟動後再下一次；沒有伺服器在跑時，指令留在 inbox，下次啟動時執行。

**`reset` 與 `delete-actions` 例外**：它們不能復原，而下次啟動時，那位玩家可能已經是另一個角色。沒有伺服器在跑時，命令列會拒絕並說明原因（結束碼 1），什麼都不留下；確定要留到下次啟動才加 `--when-started`。伺服器啟動時，也會拒絕 inbox 裡沒有這樣註明的 `reset`、`delete-actions`（回覆 `left_over`），不管是誰留下的；伺服器正在啟動的那幾秒送出的也算，看到這個回覆就再下一次。拒絕時日誌會寫指令的種類與檔名（`… was left before this start …`，不寫玩家）；回覆檔一天後會清掉，日誌是之後唯一的紀錄。伺服器正在停止、已經不收指令時送出的，命令列會收回並說「沒有執行」（結束碼 1）；收不回的（已經被取走）說「不知道有沒有做」（結束碼 3）。

**還有沒有沒做完的事**：`play admin … unfinished` 列出每一筆的玩家 id、種類（`delete`、`reset`、`create`）、識別碼、開始時間、卡住的步驟與錯誤。伺服器在跑時由它回答；沒有在跑時直接讀 `players.json` 與世界裡每位玩家的檔（標著「移除中」的也算），什麼都不改。只有確認沒有才回 0，腳本可以照結束碼判斷：

| 結束碼 | 意思 |
| :--- | :--- |
| 0 | 確認沒有沒做完的事 |
| 4 | 還有，已列出 |
| 1 | 讀不到、世界存檔不完整（有玩家檔卻沒有 `world.json`），或這裡不是用過遊玩 API 的 `<data>`：不知道有沒有 |
| 2 | 用法不對；`--wait 0` 也是，因為這個指令問的就是答案，不能不等 |
| 3 | 現在無法確定，稍後再問一次：`--wait` 秒內沒有回答（不會留下指令）、世界正在重新開啟，或讀檔時伺服器剛好啟動 |

**玩家要求連角色一起刪掉時，先 `delete-actions`、完成後再 `reset`。** 只做 `reset` 不會刪客服對話與 NPC 的記憶。

伺服器執行前先把指令移到 `admin/taken/`，所以同一個指令不會執行兩次；停機時留在那裡的指令，下次啟動回覆「interrupted」而不重做。要用伺服器的使用者、同一個 `--data` 執行。容器裡用 `docker exec`（不需要啟動腳本匯出的掛載變數）：

```bash
docker exec "$(docker ps -q --filter label=com.docker.compose.service=seed-server)" \
    seed-server play admin --data /data players
```

**指令可以附帶條件**（GM 後台用，命令列不帶）：在指令檔加上 `only`，任何一項對不上就拒絕，什麼都不改變：

| `only` 的欄位 | 意思 | 對不上時的回覆 |
| :--- | :--- | :--- |
| `server` | 只給這一次啟動的伺服器。識別寫在 `<data>/play/admin/server.json`，每次啟動都換新，停機時移除；檔案不在就表示沒有伺服器在接收指令 | `server_restarted` |
| `until` | 最晚開始執行的時間（epoch 秒，最多 10 分鐘後） | `expired` |
| `character` | 只對這個角色（`play_admin.character_mark`，由 `players.json` 的紀錄算出；重新建立的角色，同名也不同） | `character_changed` |
| `event` | （`event-stop`）只停這一件事（`play_admin.event_mark`，由世界存檔的 `living.event` 算出；同一件事已經被停過一次，也不同） | `event_changed` |

這些在開始執行、玩家固定住的前一刻才核對；核對過而做完的，回覆帶 `"bound": true`。`only` 裡有不認識的欄位時回 `not_understood`，不執行。

（要用 `docker compose … exec`，先在同一個 shell 匯出啟動時的 `SEED_PACKS`、`SEED_CONFIG`、`SEED_DATA`，否則 compose 在解析 `compose.yaml` 時就停下。）

`delete-actions` 先停止這位玩家的在途作業：不再受理他的新回合與客服訊息（`503 server_busy`），並等他進行中的回合（含寫入中的 NPC 記憶）結束，最久等一個回合的排隊加執行逾時。等不到、等待中遇到停機，或這位玩家正有別的變更時，回報 `not started: …`：什麼都沒有改變，之後再執行一次。等到了才開始：等待中的客服訊息先改成 `failed`（之後才到的回覆丟掉），再刪除，刪完後恢復受理。趁客服對話還在，先核對並刪除 `quarantine/` 裡屬於他的副本。這裡按玩家 id 跨角色世代刪除。新回合檔和客服檔都在最外層另記 `player_id`，舊回合檔可從逐筆紀錄確認；舊客服副本只在訊息 id 都能對到同一位玩家時補記歸屬。無法判定的舊副本保留並以 `unattributed` 回報數量。請營運限制存取、對照同批備份核實後移除；無證據時不要靠角色名猜，依保存期限清除，非標準檔名須手動清理。即使已關閉限流，也會結清可讀的額度（步驟 `quota`），再刪掉該玩家的回合紀錄、客服對話、共用世界裡的對話歷史（含各區最後一段敘事），以及每位 NPC 記憶裡屬於他的那一組（RFC-0003 §2.3：事件、核心印象，以及整理時留下的改前備份 `consolidation.md`）；角色（名字與外觀）、旗標、見過的 NPC（`met_npcs`：在哪一區見過誰）與世界事件（文字不寫是誰，但內部欄位有玩家 id，見「營運端的資料義務」）保留，記帳或有對手的世界另保留用過的回合編號雜湊一天（`sent`，見「背包」）；玩家連角色、進度與見過的人也要刪時，先 `delete-actions` 再 `reset`；只做 `reset` 不會刪客服對話與 NPC 的記憶。開始後任何一步寫不進去或刪不掉（包括讀不到的 `quarantine/` 或記憶目錄，或世界這時必須重新開啟），指令回報 `delete_incomplete` 並說是哪一步，不會回報成功。動手之前會先在 `players.json` 記下「刪除開始了」，全部做完才劃掉，所以沒做完的由伺服器自己接著做：每幾秒再試一次，世界重新開啟之後、下次啟動開始服務之前也會做；處理問題後再執行一次也可以。卡住時日誌寫一行：卡在哪一步、什麼錯、這次操作的識別碼，以及是 `players.json` 裡依玩家 id 排序的第幾筆（不寫玩家）；同樣的步驟與錯誤不重複寫。做完之前不收這位玩家的新回合與客服訊息（`503 server_busy`）。連開始那一筆都記不下去時，什麼都沒有刪除，回報 `not started: …`，排除問題後要重新送出。`reset` 也先不再受理這位玩家的新回合，並等進行中的回合結束（等不到同樣回報 `not started: …`），再在共用世界的玩家檔標上「移除中」，再刪這位玩家的回合紀錄（含冪等資料：舊的 `client_turn_id` 不再比對）、清掉角色、記進 `play.erasure_log`，最後從世界移除他的提交標記與玩家檔（RFC-0004 §2.4）；和刪除一樣先記下「重置開始了」，中途停下時由伺服器自己接著做；下次啟動不核對這位玩家並把剩下的做完，再執行一次 `reset` 也可以。沒做完之前這位玩家的請求回 `503 server_busy`。設了 `play.erasure_log` 時，`delete-actions` 與 `reset` 完成後各記一行到那個檔（見下面「營運端的資料義務」），記不進去時回報未完成。

**作廢原因**：每個作廢的回合，伺服器日誌記一行 `a turn was voided: <原因代碼> (<作廢代碼>, turn …, request …, zone …)`，同一個原因代碼也留在 `turns/<玩家>.json` 那個回合的 `void_reason`。只記代碼與 id，不記敘事、玩家名稱或行動；API 不給玩家 `void_reason`，玩家看到的仍是作廢代碼與固定的訊息。作廢代碼是 `rule_violation` 時，原因代碼是最後一次嘗試沒過的那一項：

| 原因代碼 | 意思 |
| :--- | :--- |
| `format`、`plan_format` | 敘事或規劃的輸出不符合格式（含重複的鍵） |
| `flag` | 敘事者提了旗標，或提了現在不能成立的旗標（規劃提錯旗標不作廢：重做規劃，這回合不成立任何旗標） |
| `cast`、`plan_cast` | 安排了不得登場的人物，要求重寫後仍然如此 |
| `other_player` | 只在舊紀錄裡：以前的版本因為敘事提到某位玩家的名字而作廢。現在不會再有；給玩家看的代碼一律改成 `rule_violation`，紀錄本身不改 |
| `magic` | 沒有魔法的世界寫了魔法 |
| `repeat` | 和上一回合幾乎相同 |
| `left_out` | 旗標需要在場的人物沒有寫進場景 |
| `bad_output_empty`、`bad_output_placeholder`、`bad_output_schema` | 敘事是空白、佔位文字，或混進輸出格式的欄位 |
| `bad_output_simplified`、`bad_output_hangul`、`bad_output_kana` | 整段簡體、夾韓文、整句日文 |
| `bad_output_lines` | 台詞混進旁白或多餘的引號，分不清哪一段是台詞；只會出現在重寫，不會是作廢的原因 |
| `commit` | 提交前的最後檢查沒過 |

其他作廢的原因代碼就是作廢代碼：`turn_timeout`、`queue_timeout`、`model_unavailable`、`provider_busy`、`revalidation_failed`、`cancelled`、`server_restarted`、`internal`。`bad_output_choices`（能用的選項不到 2 個）不會是作廢的原因，只出現在下面提到的重寫與選項不足。

**格式錯誤的細節**：`format` 與 `plan_format` 後面會多一段，指出是哪一種：

| 結尾 | 意思 | 怎麼辦 |
| :--- | :--- | :--- |
| `_cut` | 模型寫到長度上限就停了 | 調高 `models.json` 的 `max_tokens`；會先思考再回答的模型，思考的長度也算在內。規劃和敘事可以分開設定（見「規劃與敘事分開設定」） |
| `_empty` | 模型回了空的內容 | 多半是模型服務的問題 |
| `_json` | 回覆裡找不到任何 JSON 物件 | 模型沒有照格式寫 |
| `_wrapped` | 物件外面還有別的文字、包在陣列裡，或 JSON 只有一部分讀得懂 | 同上 |
| `_missing`、`_unknown` | 少了欄位、多了欄位 | 同上 |
| `_choices`、`_present`、`_dialogue`、`_speaker` 等欄位名 | 那個欄位不合要求（`_speaker`：說話的人沒有列在 `present`） | 同上 |

**重寫的成效**：敘事重寫之後的結果都在日誌裡，同樣只有代碼與 id：

- 重寫成功：`a turn was written again: <前面每次嘗試的原因代碼> (right at attempt <第幾次>, turn …, request …, zone …)`。模型服務失敗後重試成功時，代碼是 `service`。
- 只因台詞而重寫，重寫的卻不能用，照前一份提交：`a turn was committed as it was before it was written again: <每次嘗試的原因代碼> (turn …, request …, zone …)`。
- 重寫後仍作廢：作廢那一行的結尾多了 `, after <前面每次嘗試的原因代碼>`。
- 正文沒問題、選項仍不足而照常提交：`a turn was committed short of choices: …`，結尾同樣帶 `, after …`；重寫的不能用而照前一份提交時，最後再加 `, as it was`。
- 玩家只是看看四周（整句只有看的動詞、方向與看的東西，例如「四處看看」「看看那塊木牌」；出現任何其他字就不算），而模型寫的都不能用：`a turn that only looks was told by the engine: <每次嘗試的原因代碼> (turn …, request …, zone …)`。這種回合不作廢，由引擎寫，沒有人物與旗標：玩家在這一區還沒有歷史時用該區 README 的開場引言，之後只寫他看了看、一時沒有看出更多，以及現在的時段與天氣（認不得的天氣不寫），不說玩家在哪裡，也不說四周有沒有動靜。額度比照作廢退還，算在同一個 `refunds_per_hour` 裡；提交之後才停機的，復原時照樣退還。模型服務連不上時仍照常回 `model_unavailable`；提交前世界改變時，仍會作廢為 `revalidation_failed`。

一個回合只會有其中一行。照前一份提交的兩種，最後一個代碼是重寫那一次壞在哪裡。

某個代碼的成功率＝第一種裡有它的行數，除以這五種裡有它的行數（第三、四種只看 `after` 之後，照前一份提交的不看最後一個代碼；第五種是引擎代寫，重寫都沒有成功，也要算進分母）。規劃的重試不計，另記一行：`a turn was planned again: <代碼> (turn …, request …, zone …)`，代碼是 `plan_flag`（提了不能成立的旗標）、`plan_cast`（安排了不得登場的人物）、`plan_format_…` 或 `plan_service`；引擎代寫的回合沒有這一行，規劃的代碼列在第五種那一行裡。作廢那一行的 `after` 也會列出它們。旗標檢查沒讓旗標成立時另記一行：`a flag was not established: <代碼> (turn …, request …, zone …)`，代碼是 `plan_flag_unmet`（玩家這一回合還沒做到）或 `plan_flag_unchecked`（沒有得到答案：一直出現就是決策服務有問題，任務會沒辦法推進）。

**保留名**：`play.reserved_names`（`server.json`）用來保留冒用會誤導別人的稱呼，例如客服的顯示名、管理者的稱號、世界觀裡的重要人物；名字和別的玩家的行動或敘事用詞相同沒有任何影響，不必為此保留常見的詞。世界事件的文字不寫玩家名稱；`world.json` 的私人事件另有 `actor`（玩家 id）與 `zone` 兩欄，只供營運查證，沒有程式讀它們，也不進任何回應或模型請求。`play.name_guard_window` 已經沒有作用：設定檔裡還有它時照常啟動，並記一行說明。

**用網頁操作**：[`gm-console/`](gm-console/README.md) 是給營運者的後台，獨立的程式，只在本機監聽。它走同一個指令目錄，沒有給 seed-server 加任何端點。

### 模型用量紀錄

伺服器把每個回合用掉的模型 token 記在 `<data>/play/usage/YYYY-MM-DD.jsonl`，每個回合一行、每則客服一行。日界線與每日額度相同（`play.rate_limits.daily_reset_timezone`）。

```json
{"at": "2026-12-22T14:00:00Z", "kind": "turn", "zone": "zone-a", "outcome": "voided", "reason": "repeat",
 "calls": [{"use": "narration", "again": true, "model": "…", "n": 1, "length": 0, "error": 0, "unknown": 0,
            "written": 1, "seconds": 7.4, "input": 5120, "cached": 4096, "cached_input": 5120, "no_cached": 0,
            "output": 900, "reasoning": 620, "reasoning_output": 900, "no_reasoning": 0}],
 "unfinished": 0}
```

| 欄位 | 意思 |
| :--- | :--- |
| `at` | 回合**開始**的那個小時（UTC）。跨過時段或日界線的回合都算在開始那一刻 |
| `outcome`、`reason` | 提交或作廢，與作廢的原因代碼（見上面「作廢原因」）；客服是 `answered`、`failed`（停機時還沒回覆的，`reason` 是 `server_restarted`，已經回來的呼叫照樣列在 `calls`） |
| `use`、`again` | 用途：`plan`、`narration`、`decision`、`embedding`、`support`；`again` 是同一回合重做的那幾次 |
| `n`、`length`、`error` | 呼叫次數、寫到長度上限就停的次數、失敗的次數（包括有回應、但內容不能用的；這種照樣有 token 數）。送出之前就被擋下的（題目太長）不算呼叫 |
| `written` | 其中寫文字的呼叫有幾次（決策也可能由文字模型回答）。「到長度上限」的比例要用它當分母 |
| `input`、`cached`、`output`、`reasoning` | token 數。`cached` 是輸入的一部分，`reasoning` 是輸出的一部分；服務沒說或說得不合理就是 `null` |
| `cached_input`、`no_cached` | 有說多少輸入是快取的那些呼叫，輸入共多少；有輸入卻沒說的有幾次。算快取比例要用 `cached` 除以 `cached_input`，不能除以全部的 `input` |
| `reasoning_output`、`no_reasoning` | 同上，換成輸出與推理 |
| `unknown` | 沒有回報用量的呼叫次數 |
| `unfinished` | 停機時還沒回來的呼叫次數，可能照樣要付錢 |
| `corrects` | 只在更正時出現：這個回合先前記成作廢，後來確認世界已寫入。呼叫與前一行相同，加總時要從原本的結果扣掉、改算在這一行 |

- **沒有識別碼，但不等於不能對照。** 裡面沒有玩家 id、回合 id、名字或任何文字，所以不能依玩家查找，`delete-actions` 與 `reset` 也不動它。但小規模的伺服器，可以從時間與區域對照出是誰在玩，所以時間只記到小時。給玩家的隱私說明要寫到這份紀錄、它的保存期，以及要求刪除時不會清掉；`play.consent.notice` 的預設文字與下面的範例都有寫。
- **不記錢。** 供應商回報的費用與額度都不讀。費用由 GM 後台依價目表換算（見 [`gm-console/README.md`](gm-console/README.md)）。
- **不影響回合。** 送給模型的請求一個位元組都不變；用量缺漏或寫不進檔案時，回合照常，寫檔失敗只記一行日誌。
- 被取消或逾時的回合，等它放棄的呼叫回來才寫，因為那些呼叫照樣要付錢。伺服器當掉時，還沒寫的那幾行會遺失；重啟後恢復或更正的回合不另外記。
- 日終的記憶整理目前不呼叫模型，所以沒有背景工作的紀錄。
- 保存 `play.usage_retention_days` 天（預設 400），到期整天刪除。不需要跨年比較的部署可以設短一點；後台只用到最近 30 天。

### 升級

**從 0.1.0 升到 0.2.0**（0.1.0 只有 `/mcp`，沒有遊玩 API）：

1. 記下現在跑的是哪一版，退版時要用：checkout 的 commit（`git rev-parse HEAD`）與映像（`docker inspect --format '{{.Config.Image}}' <容器>`；自己設過 `SEED_IMAGE` 的，記下那個值）。然後停止伺服器，備份 `<data>`，更新 checkout。
2. 用啟動腳本時，直接再執行同一個指令：映像標籤是新的 `the-seed/seed-server:0.2.0`，本機還沒有，腳本會從更新後的 checkout 建一個，再換掉容器。用 `pip` 安裝的，重跑 `sdk/python/dev-install.sh` 與 `pip install -e server/seed-server`（會多裝 `markdown-it-py` 與 `mdurl`）。
   - 自己設了 `SEED_IMAGE` 的，標籤不會自己變：換一個新名字，或先移除舊映像，不然跑的還是舊程式。
   - 同一個版本裡更新 checkout（標籤沒變）也一樣：先停止，再 `docker image rm the-seed/seed-server:0.2.0`，腳本才會重建。
   - 確認跑的是新版：`initialize` 回答的 `serverInfo.version` 是 `0.2.0`。
3. 看 `/health`。稽核比 0.1.0 嚴：跨區檢查用完工作量預算、沒有做完時，`seed audit --strict` 現在算失敗（以前只警告），`/health` 就是 `503`；同一區有兩位 NPC 的名稱正規化後相同、`npc_id` 是 `player`、任務或 NPC 永遠等不到自己要的旗標，也會是錯誤。先用新版跑一次 `seed audit --strict` 再升級。
4. 遊玩 API 預設關閉，不設定就和以前一樣只有 `/mcp`。要開的話見「部署要給的東西」；`play` 這個鍵 0.1.0 不認得，退版前先從 `server.json` 拿掉。

退回 0.1.0：

1. 停止伺服器，把 checkout 換回升級前記下的 commit，`server.json` 拿掉 `play`。
2. 把 `SEED_IMAGE` 改回升級前的值；當時沒有設就清掉（`unset SEED_IMAGE`，PowerShell 是 `Remove-Item Env:SEED_IMAGE`）。留著新的值，舊腳本看到那個映像存在就會直接用它，跑的還是 0.2.0。升級時是移除舊映像、沿用同一個名字的，那個名字現在就是 0.2.0：先 `docker image rm` 它，腳本才會從舊 checkout 重建。
3. 放回備份的 `<data>`，再啟動。沒有開過遊玩 API 的 `<data>` 只有 token，兩版通用。
4. 確認 `initialize` 回答的 `serverInfo.version` 是 `0.1.0`；`/health` 是 200 不能證明這件事。

以下各段給跑過遊玩 API 試行版的人。新版第一次啟動時，把舊版（還沒有版號的試行版）的 `<data>/play/` 轉成現在的形狀，不需要另外執行命令：

- `world/world.json` 多了各區已整理到的日子；`world/players/<玩家>.json` 改成每區一份對話歷史，並收進去過的區域、開場與 `state_version`；`players.json` 拿掉這幾項；每位 NPC 的記憶拆成世界一組、每位玩家一組。
- 所有核對（世界包、回合紀錄與世界存檔是否同一時間）通過之後才寫，核對不過就什麼都不改。中途停機，下次啟動會接著做完，結果相同。
- **升級前先停止伺服器，備份整個 `<data>`。** 舊版讀不懂新的玩家檔與 `world.json`，會拒絕啟動；要退回舊版，只能放回升級前的整份 `<data>`，升級後的進度不會保留。

加上 `met_npcs`（見過的 NPC）的這一版：

- 不需要遷移步驟，沒有這個鍵的玩家檔照常開啟，下一次寫入（回合、換區）時才多出它。**玩家檔一被新版寫過，舊版就會拒絕啟動**，不能只退程式；要退回去，連同升級前的整份 `<data>` 一起放回。
- 升級前先用新版跑 `seed audit --strict`（不加 `--strict` 時，有錯誤也可能回報成功）。同一區有兩位 NPC 的顯示名稱只差在全半形、大小寫或看不見的字元時，現在是錯誤，共用世界開不起來；先改名，再照一般的世界包變更流程接受。
- 先升級伺服器，再把 `play.auth.return_paths`、`play.travel.open_zones` 與 `play.scenes_file` 加進 `server.json`；退版前先移除它們（舊版不認得這些鍵，空清單也會拒絕啟動）。
- 會在 `POST /play/v1/turns` 帶 `zone` 的客戶端，要在伺服器之後上線、在伺服器之前退版：舊版不收這個欄位，每個新回合都會是 `400 bad_request`。先看 `session.accepts` 有沒有 `turn_zone` 再送的客戶端沒有這個限制。
- 在 NPC 卡或任務使用 `publicly_known`、`until_flags` 之前，讀這個世界包的每一處都要先升級（舊版載入器會拒絕整個區域）。加上標記是世界包變更，要用 `--accept-pack-change` 接受一次；接受的那次啟動就會寫下新的鎖，之後不必再帶（寫不進去時，下次啟動要再接受一次）。

上線前最後一批修正的這一版：

- 不需要遷移步驟。`players.json` 的每位玩家多一個 `view` 與 `member_seen`（最後一次確認他是成員的時間）、`member_due`（這一版自己排的下次重檢時間），`support/` 的每個檔多一個 `player_id`，還原做完後多一個 `restored.json`；舊版讀得懂這些檔，會略過它們。
- **成員重檢的期限**：Discord 一直查不到時，最後一次確認後滿 4 個間隔（預設 24 小時）就要重新登入。舊版沒有記最後一次確認的時間，所以第一次載入時，由它排的下次重檢時間與失敗次數推回去並固定下來，之後只有 Discord 的回答會更動它。退回舊版再升級時也這樣推一次（舊版改過重檢時間才推），取推得的與原本記的較晚者，所以不會因為一次查詢失敗就把人登出。**取捨**：舊版在停機期間會把失敗算得比較晚，那段停機的時間推不出來，期限最多晚同樣的長度，而且只有升級那一次；Discord 回答一次就正確。
- **預設的同意說明改了**（加上模型用量紀錄，並分清哪些資料不論是否同意都會保存）。開了 `play.consent` 而沒有自己寫 `notice` 的部署，升級時把 `play.consent.version` 加一，讓玩家重新看過；自己寫 `notice` 的，補上模型用量紀錄後也加一。預設說明裡的天數取自 `action_retention_days`、`support_retention_days` 與 `usage_retention_days`；改了天數也要加一。
- 第一次啟動時，兩位玩家的客服紀錄裡有同一則訊息（還原或搬移時放錯檔名）的檔會一起移到 `quarantine/`，移動前先把是哪幾個檔寫進 `conflicts.json`，全部移完才刪：中途停止時，下一次啟動先移完再做別的，所以不會有一份留下來被當成別人的。玩家要求刪除資料時，隔離目錄裡掛在別人檔名下、寫著是他的或含有他的訊息的副本也一併移除（兩份都說不出是誰的，兩份都刪）；兩位玩家有同一個 Discord ID 時，日誌記一行，這個 ID 在修好 `players.json` 之前不能登入。
- 模型安排了不得登場的人物時，先要求重寫一次，第二次仍然如此才作廢（以前第一次就作廢）。
- 帶著失效 session 的舊分頁，在玩家重新加入 Discord 之後仍是 `403 not_member`，直到那個 session 到期或登出（以前會變成 `401`）。
- **`play.erasure_log` 所在的目錄或往上任一層屬於別的使用者（`root` 不算），或別人改得了時，拒絕啟動**（不是 sticky 目錄的 `0775`、`0777` 都算）；`play.support.persona_file` 寫絕對路徑時，連結指到的每一層現在也看。Linux、macOS 才有，經啟動腳本用 Docker 的不受影響。升級前先看：`namei -l <紀錄檔的路徑>`（Linux）。

加上「沒做完的事會接著做」的這一版：

- 不需要遷移步驟。`players.json` 的玩家紀錄多了 `unfinished`（只在有事沒做完時）與 `membership`（這一次成員資格的識別），`sessions.json` 裡因成員資格結束的 session 多了 `ended`，`play.erasure_log` 的刪除與重置多了 `operation`。
- 沒做完的刪除與重置由伺服器自己做完，不必等人再下指令。做完之前，正在刪除的玩家不能送出回合與客服訊息。
- 以前建立失敗、還占著名稱的角色（世界裡有，`players.json` 沒有角色，也沒有玩過回合），第一次啟動時收掉。
- 世界人數已滿時回 `503 world_full`，以前是 `409 name_taken`。自己寫的客戶端要補這個代碼的文字。
- **退回舊版之前，先讓新版把沒做完的事做完。** 舊版看不懂 `unfinished`，不會接著做，也不會擋住那位玩家；之後再升級時，原本的刪除會從頭執行，連退版期間的新內容一起刪掉。步驟：
  1. 新版還在跑時執行 `seed-server play admin --data DATA unfinished`。結束碼 0 才往下；1、2、3 都是「不知道」，不可以當成沒有。
  2. 結束碼 3 表示還不能確定（包括正在寫入的世界提交，不必等到逾時）；4 表示有事未完成。先停止接收新操作和管理指令，讓排隊中、執行中或待寫回的回合、客服訊息（含 `pending`）、管理命令和世界變更做完。等玩家紀錄、登入狀態、封鎖名單、公告與撤回同意寫完。照清單處理刪除、重置和未完成的建角（含 `never made`）。若有 `quota`，用新版重啟核對未結清的扣額；已結算且仍應扣額的紀錄不擋退版。再查到 0。
  3. 停止伺服器，再執行同一個指令一次（這時它直接讀檔），仍是 0 才換成舊版。兩次都會看 `play/world/memory/.return`、非空的 `play/world/pack-change/` 和 `play/admin/inbox/` 裡的命令。停服後也查 `play/admin/taken/` 裡的中斷命令（兩個目錄都只認啟動時會接手的命令檔，忽略 `.DS_Store` 等雜檔）。若有這些殘留、世界玩家檔待回復、排隊中、執行中、提交未定或待更正的回合，或 `play/support/` 裡還有 `pending`，先用新版重啟核對結果（中斷的客服回覆會記為失敗，不會重送）。客服紀錄讀不到也不能退版。若世界玩家檔在 `players.json` 找不到對應紀錄（`orphan`），先核對是否還原了同一時間的整份資料。處理後從第 1 步重查。

加上 `until_flags`、地點比對與「只看」的這一版：

- 多了一個相依套件 `markdown-it-py`（與它需要的 `mdurl`），都是純 Python。用 `pip` 安裝 SDK 或建置映像時會一起裝；用 `--no-deps` 更新既有環境的，要先自己裝：`pip install "markdown-it-py>=4.3,<5"`（會一起裝 `mdurl`）。沒裝或版本更舊都起不來，並會說明原因。
- 不需要遷移步驟。世界包用到 `until_flags` 時，才需要先升級讀它的每一處；那之後，玩家檔的對話會記下當時說過話的這種人物，舊版讀不了，要退版就得連同那之前的整份 `<data>` 一起放回。沒有用到的世界包，存檔格式不變。
- 沒有使用新欄位的世界包，送給模型的請求與結果也有幾處和以前不同：
  - 規則第 23 條與規劃的提示各多一段：有【本區地點】的區域，玩家要去的地方哪裡都沒有寫到時，寫他這一次沒有找到，不編內容，也不斷言它不存在。
  - 【相關地點】用地名的一部分就能對上，不必寫出整個名稱；地點說明裡的字，要連續三個字以上相同，或玩家說要去、問在哪裡時兩個字也算；數字、數量、英文字與 NPC 的名字都不算。照 README 的順序列；兩個地名互相包含時，只附說得比較完整的那個。
  - 開場與地點改由 CommonMark 解析器（`markdown-it-py`）讀 README：程式碼、HTML 註解與標籤、連結定義、引用裡的清單都不送，註解也不進名稱與標題。沒有關上的程式碼區塊會把後面整份（在清單項目裡時，是那個項目剩下的部分）一起帶走，稽核會說少了哪些地點。標成「隱藏」的清單項目（粗體名稱裡、名稱後面，或沒有粗體時寫在開頭或括號裡）不再送出，連同底下和縮排比它深的項目都不送，編號清單也一樣；以前會送，而且名稱不帶「隱藏」兩個字。
  - 開場只收純文字段落（可以有粗體、斜體與反引號）；引用裡有別的東西就沒有開場。升級前先用新版跑 `seed audit`，被略過的開場都有一句警告。
  - 玩家說到同一個世界包的其他區域時（完整區名、「第 2 層」「第二層」，或句尾的「回渡口鎮」這種半個區名），請求會說那裡在別的區域。`play.travel.closed_zones` 裡的區不說。
  - 玩家說到引擎清單裡「作者沒寫就不該有」的地方（「暗門」「密室」「地窖」「藏寶室」這類），而作者資料與前文都沒有時，請求會多一段「沒有寫到的地方」，規劃與敘事都不得寫成存在。
  - 玩家的行動裡，以 `【` 或 `=====` 開頭的行，前面會加上「玩家寫：」再送給模型（規則第 24 條與規劃的提示說明它是玩家的字）；存下來的原文不變。
  - 只是看看四周的句子，不會因為模型寫壞而作廢；這種回合的額度比照作廢退還。認不出來的看法照舊作廢並退還額度。沒有指名看什麼的句子（「四處看看」）不能成立任何旗標；「看看那個箱子」照舊可以。
  - 任務還在等前置旗標（`prerequisites` 裡是旗標的那幾項，或它自己每個旗標都還要別的任務的旗標），或標題寫到還沒登場的 NPC 時，標題、內文與旗標都不送給模型。這時沒有 `trigger` 的旗標也不能成立；有 `trigger` 的照舊可以，規劃者只收到 `trigger`。被 `until_flags` 結束的任務同樣不送。開場卡用同一個判斷。
  - 開場送給模型的字和玩家看到的一樣，不帶粗體、斜體與反引號的標記。
  - `seed audit` 會列出每份 README 被當成隱藏的名稱（`note`），以及每個沒有 `trigger` 的旗標和任務內文寫到它的那一行（`suggestion`）。兩種都不算警告，也不會讓稽核失敗；那一行只給作者看，不送給任何模型。
  - 稽核多了幾種警告：開場那段引用不能用、程式碼區塊沒有關上、只有一個字的地名（和以前一樣不算地點），以及地點說明寫到有登場條件的 NPC、還沒開放的內容（「解鎖」「完成…後開啟」）或像 HTML 的行。

加上世界事件、較快的世界時鐘、同區並行與 3D 站位的這一版：

- 不需要遷移步驟，升級後不改設定、不改世界包就照原本的方式運作。**升級前先停止伺服器，備份整個 `<data>`**，連同當時的 `server.json` 與世界包，並**記下備份開始的時間**（UTC，RFC 3339）：退版要用。
- **和以前不同**，不必設定就會這樣：
  - 供應商回 `429`，或帶 `Retry-After` 的 `503` 時，回合會等，不再立刻再問一次就作廢。沒有帶 `Retry-After` 的 `503` 照舊。
  - 等不到時的作廢原因是新的 `provider_busy`（以前是 `model_unavailable`），也包括帶 `Retry-After` 的 `503`；還沒拿到規劃或第一次敘事的一律退還額度。
  - 客服的內容在真的送出時才讀，不是玩家按下送出時。自己寫的客服要自己呼叫 `context.fresh()`。
  - 等了 20 秒的回合先於所有後到的；`queued` 的事件 id 從 1 起。
- **預設的同意說明又補了一句**（不論是否同意，遊戲都會把行動和前面的內容交給模型處理）。開了 `play.consent` 而沒有自己寫 `notice` 的部署，把 `play.consent.version` 加一；自己寫的，確認裡面有交代這件事。
- `server.json` 的 `play` 多了十三個選用的鍵：`zone_running_max`、`model_calls_per_minute`、`memory_half_life_days`、`memory_consolidate_days`、`weather_minutes`、`weather_stay_percent`、`scenes_file`、`check_flags`、`fight_written`、`fight_texts_per_minute`、`hunts`、`presence`、`loop`。先升級伺服器再加。
- **存檔多了 `living`，有內容時才寫。** 舊版不認得它，讀到就拒絕啟動。寫進去的時機：
  - `world/world.json`：有事件在進行或曾經結束過（歷史會一直留著）；事件讓鐘停過，之後一天內；營運者指定了今天或之後某天的天氣（那一天過完，時鐘推進時就清掉）。
  - `world/players/<玩家>.json`（連同裡面回退用的 `previous`）：這位玩家聽過報時；剛完成有 `afterwards` 的任務，到下一回合為止；行動算進了進行中事件的計數。
  - 世界包有 `items.yaml`：玩家的錢與東西記在玩家檔（建立角色時就寫，舊角色在下一個提交的回合寫），有庫存的交易賣出幾件記在世界檔。`delete-actions` 留著它（和旗標一樣，裡面沒有玩家寫的字），重置角色才會沒有。
  - 世界包沒有 `chimes`、`events/`、`afterwards`、`items.yaml`，也沒有指定過天氣的世界，不會有它。
- **退回上一版**：
  1. 停止伺服器。
  2. 從 `server.json` 拿掉上面十三個鍵：舊版不認得，會拒絕啟動。
  3. 換回升級前的世界包（用到新欄位的檔案舊版讀不了）。
  4. **放回升級前備份的整份 `<data>`**，不要只換程式，也不要手動刪 `living`：玩家檔、世界檔與回合紀錄要是同一個時刻的。升級後的進度不會保留。接著照下面「營運端的資料義務」的**手動回退**做完，不能直接用平常的方式啟動：設了 `play.erasure_log` 時，舊版會認出這是較舊的備份而拒絕啟動，要帶 `--after-restore 〈備份開始的時間〉` 啟動一次，把備份之後的刪除、重置與撤回同意重做一遍；`erasure_log` 那個目錄保留現在的，不要放回舊的。做完之後**所有玩家要重新登入**。只有整份 `<data>` 裡都沒有 `living`、世界包也沒有換過時，才可以留著現在的 `<data>`。
  5. 已開著的 3D 分頁不必重新整理：舊版伺服器不收站位，分頁會自己不再送。

### 部署要給的東西

| 項目 | 放哪裡 |
| :--- | :--- |
| `play.enabled`、`play.auth.discord_client_id`、`play.auth.discord_guild_id`、`play.auth.redirect_uri`（`https://` 加主機名；只有 loopback 可以是 `http://`）、`play.auth.post_login_path` | `server.json` |
| `play.auth.return_paths`（選用，預設 `[]`：登入後可以回到的其他頁面，最多 16 項、每項最多 256 字元；格式與部署時的確認見下面「登入後回到的頁面」） | `server.json` |
| `allowed_origins`（只放網頁客戶端的來源）、`play.trusted_proxies`（反向代理在同一台主機時是 `["127.0.0.1"]`，容器另見下面） | `server.json` |
| `play.travel.closed_zones`（換區不開放的 zone id；預設空）、`play.travel.open_zones`（不論進度都能直達的 zone id；預設空）、`play.model_call_factor`（回合模型呼叫的上限倍數，1～8，預設 2）、`play.model_calls_per_minute`（每分鐘文字呼叫上限，預設 0 不限） | `server.json` |
| `play.voided_turns_per_hour`（每位玩家每小時最多幾個作廢的回合，之後 `429`；至少 10，預設 60）、`play.refunds_per_hour`（其中最多幾個退還次數；至少 1，預設 10）；不論限流開不開，客服訊息失敗用同樣的數字 | `server.json`；見上面「常開的上限」 |
| `play.usage_retention_days`（模型用量紀錄保存幾天，預設 400） | `server.json`；見上面「模型用量紀錄」 |
| `play.world_clock_seconds`、`play.world_clock_minutes`、`play.memory_half_life_days`、`play.memory_consolidate_days`、`play.weather_minutes`、`play.weather_stay_percent`（世界時鐘，與跟著它調的記憶、天氣步調） | `server.json`；見上面「讓世界的一天短於現實的一天」 |
| `play.zone_running_max`（同一區最多同時執行幾個回合，預設 1） | `server.json`；見上面「回合」 |
| `play.fight_written`（哪些戰鬥回合由模型寫：`turns`、`ends`、`none`；預設 `turns`）、`play.fight_texts_per_minute`（全站戰鬥一分鐘最多請模型寫幾次，預設 10，0 是都不請） | `server.json`；見上面「戰鬥」 |
| `play.hunts`（3D 場景裡打贏，照世界包給東西；預設關） | `server.json`；見上面「3D 場景裡打贏拿東西」 |
| `play.loop`（3D 場景裡喝藥、休息、學過的事、手上的劍；預設關） | `server.json`；見上面「3D 場景裡喝藥、休息、學過的事」 |
| `play.npc_memory_tier`（沒有人格檔的 NPC 的記憶等級，`COMPANION` 或 `VENDOR`；預設不設，什麼都不記） | `server.json`；見上面「NPC 記憶的等級」 |
| `play.check_flags`（成立旗標之前多問一次決策模型：玩家這一回合真的做到了嗎；預設關） | `server.json`；見上面「旗標成立前的檢查」 |
| `play.support.persona_file`（客服人格檔；不設就沒有客服）、`play.support.display_name`（客服顯示名稱，1～24 字，預設「客服」） | `server.json` 寫檔名；檔案放 `<data>/secrets/<檔名>`（0600、目錄 0700），或在 POSIX 上寫絕對路徑（擁有者是伺服器的使用者、0600、只有一個連結，每一層上層目錄只有它或 root 可寫，或是 sticky 目錄，路徑中間的連結指到的每一層也算；Windows 只接受 `<data>/secrets/` 底下）。repo 只附中性範例 `server/examples/support-persona.example.md`，真正的人格檔不進 repo |
| Discord client secret | 環境變數 `SEED_DISCORD_CLIENT_SECRET`，或 `<data>/secrets/discord_client_secret`（只有伺服器的使用者能讀） |
| Discord 機器人 token（查成員資格用；機器人必須在那個伺服器裡） | 環境變數 `SEED_DISCORD_BOT_TOKEN`，或 `<data>/secrets/discord_bot_token` |
| `play.rate_limits.enabled`（**預設關**）與 `turns_per_day`：沒開的話，任何成員都能一回合接一回合送，費用沒有上限；啟動日誌會警告 | `server.json` |
| 模型設定 | `--models FILE` 或 `<config-dir>/models.json`；金鑰放它指名的 `SEED_*` 環境變數（預設 `SEED_LLM_API_KEY`） |
| `play.erasure_log`（刪除與角色重置的完成紀錄；絕對路徑，必須在 `<data>` 與它的備份之外） | `server.json`；見下面「營運端的資料義務」 |
| `play.scenes_file`（選用：3D 頁的 `scenes.json` 的絕對路徑，讓敘事者知道場景裡的人站在哪，RFC-0004 §2.19） | `server.json`；檔案和 3D 頁用的是同一份，放在伺服器讀得到的地方（容器就放 `/config`）。只在啟動時讀，改了句子要重新啟動。讀不到或格式不對時拒絕啟動，並指出是哪一個。退回沒有這個鍵的舊版之前先拿掉 |
| `play.presence`（選用，預設關：玩家在 3D 場景裡看得到彼此走動） | 同一位玩家只顯示一次，重連時最多兩條連線重疊（含握手中）。所有相遇連線合計最多 `max_connections - play.max_streams - 1` 條，另受 `max_people` 人數上限限制；滿了回 429。`server.json`，例：`{"enabled": true, "max_people": 40, "scenes": {"harbor": {"zones": ["zone-021"], "bounds": [-140, -140, 240, 240]}}}`。`scenes` 的代號與 3D 頁的清單相同；`zones` 是這個場景走得到的區，人在同一區才看得到彼此，寫了世界包沒有的區就拒絕啟動；`bounds` 是場景座標（公尺：最小 x、最小 z、最大 x、最大 z）。其他鍵：`shown_max`（每人最多看到幾人，20）、`radius_m`（多遠以內，60）、`names`（同意的人，名字給旁邊 4 公尺內的人看；預設不給）。每人佔一條連線，也佔一個執行緒，所以 `max_people` 加 `max_streams` 要小於 `max_connections`（預設 64）；60 人同時在線用 `max_people` 60、`max_streams` 96、`max_connections` 224。反向代理要放行 WebSocket。**總開關**：`enabled` 改成 `false`（或拿掉整個鍵）再重新啟動，一切回到沒有這個功能的樣子，不用重建映像。位置只在記憶體裡，不寫檔、不進日誌、不給模型。擋了誰寫在 `<data>/play/blocks.json`（只有玩家 id，每人最多 500 個），關掉功能也留著，`reset` 與 `delete-actions` 會清掉那位玩家擋的人；別人擋了他，那是別人的，留著。退回沒有這個功能的舊版時檔案也留著，舊版不看它；那段期間重置或刪除過的人，新版下次讀這個檔時自動清掉，不用另外處理。這個檔壞了：開著功能就不啟動，關掉功能照常啟動，但重置與刪除會回報沒有完成，直到檔案修好或移走。分頁沒人看超過一分鐘就讓出連線，回來時自己接上。預設的同意說明會多一段；自己寫 `notice` 的要自己補上，並把 `play.consent.version` 加一。退回舊版前先拿掉這個鍵 |
| `play.consent`（資料蒐集同意，預設關）：`enabled`、`question`（問句，1～300 字、單行純文字；預設「可以用你的遊戲資料改善這個世界嗎？」）、`notice`（隱私說明，0～2000 字純文字、可換行：保存什麼、用途、怎麼申請刪除、刪除之後還留著什麼；範例見下面「隱私說明的範例」）、`version`（說明改版時加一，1 起；玩家要重新回答） | `server.json`；問句與說明是部署自己的文字，特定世界的名稱只寫在部署設定，不進 repo |

**登入後回到的頁面（`play.auth.return_paths`）**：每一項是本站的路徑，寫的就是瀏覽器讀到的，例如 `"/scenes/harbor/?seed=1"`。路徑以 `/` 開頭，只用 `A–Z a–z 0–9 - _ . ~ /`，沒有 `//`、`.` 或 `..` 段；可以接一個 `?` 與 `名稱=值`（以 `&` 相接、同一組字元），名稱不重複，也不能是 `code`、`state`、`login_error`。其他字元（包括 `%`、`#`、反斜線、空白、非 ASCII）一律不收；伺服器自己回答的 `/play`、`/mcp`、`/health` 與它們底下的路徑也不收，因為那裡沒有頁面。啟動時不符就拒絕並指出第幾項。伺服器檢查不了頁面本身，所以加進清單前要在正式的代理設定下逐項確認：不帶任何憑證就打得開、不會依網址參數再轉址到別處；再以它當 `return_to` 走一次完整登入，確認每一跳都在本站、最後停在這一頁。登入失敗也回到這一頁，網址多一個 `login_error`（`denied`、`not_member`、`unavailable`），頁面要能說明；`state` 對不上時才到 `post_login_path`。

祕密不能寫進 `server.json`（寫了會被拒收並說明該放哪裡），也不會出現在回應或日誌裡。`play` 底下其他鍵見 `theseed_server/settings.py`（RFC-0004 §2.13 的表，加上世界時鐘的兩個鍵與 `support`）。CSRF 用的金鑰第一次啟動時自動產生在 `<data>/secrets/play_key`。

**容器與祕密**：`compose.yaml` 只寫變數名稱（`SEED_LLM_API_KEY`、給文字模型另一把用的 `SEED_TEXT_API_KEY`、`SEED_DISCORD_CLIENT_SECRET`、`SEED_DISCORD_BOT_TOKEN`），值取自啟動腳本執行時主機的環境變數，主機沒設就不會傳進容器。`models.json` 指名別的變數時，要把那個名稱加進 `compose.yaml` 的 `environment`。不想用環境變數時，兩個 Discord 祕密可以放 `<data>/secrets/` 的檔案（擁有者是容器使用者、0600）；模型金鑰目前只能走環境變數。

**時區**：`play.rate_limits.daily_reset_timezone` 不是 `UTC` 時需要系統的時區資料庫；Windows 上的 Python 預設沒有，要先 `pip install tzdata`，否則啟動時拒絕這個設定。原生 Windows 上 `<data>/secrets/` 的「只有伺服器能讀」是看 ACL（`SaveRoot.read_private`），容器裡則是 POSIX 權限位元。

反向代理（RFC-0004 §2.14）：只把網頁靜態檔與 `/play` 轉給伺服器，`/mcp` 不對外；`Origin`、`X-Seed-CSRF` 與 `X-Seed-View` 原樣轉發，回應的 `X-Seed-View-Checked` 不要拿掉（部署後經正式的代理帶一個錯的 `X-Seed-View` 讀 `/play/v1/me`，必須是 `409 view_changed`）；`X-Forwarded-For` 由代理補上；SSE 端點關閉緩衝，讀取逾時大於 `queue_timeout_seconds + turn_timeout_seconds + 30` 秒。存取日誌對 `/play` 記的是 `X-Forwarded-For` 算出的用戶端位址。

在容器裡跑時，主機上的反向代理連進來的位址是 Docker 網橋的閘道（常見是 `172.17.0.1`），不是 `127.0.0.1`：`trusted_proxies` 只放 `127.0.0.1` 的話，伺服器不讀 `X-Forwarded-For`，所有玩家的用戶端位址都是那個閘道。session 有效的請求不受影響；只有驗證失敗的計數與登入的位址上限會把所有人算成同一位址。要讀它，就把閘道位址也放進 `trusted_proxies`，並確認只有反向代理連得到那個埠。對端不在 `trusted_proxies` 卻帶了 `X-Forwarded-For` 時，伺服器記一行警告（只記一次）。對端在 `trusted_proxies` 裡、但 `X-Forwarded-For` 算不出用戶端（每一跳都是受信任代理，或有一跳不是位址）時，用戶端位址就是代理本身，伺服器另記一行「用戶端位址等於代理」的警告（只記一次）：通常是前一層代理用自己的位址改寫了這個標頭，或前一層也被列進了 `trusted_proxies`。`/play` 的請求在判斷 framing 與 Origin 之前就算出用戶端位址，所以被這兩者拒絕（例如 Origin 不符的 `403`）的日誌行也記用戶端位址。

代理不只一層時（例如對外的通道把連線交給本機的反向代理），要讓轉給伺服器的那一層信任前一層並沿用它補上的 `X-Forwarded-For`；否則每個玩家的位址都會是前一層的本機位址，所有人共用登入的位址上限，任何人連送幾次登入就能擠掉別人正在進行的登入。上線前從外部登入一次，確認存取日誌的 `/play` 記的是真實的用戶端位址。代理自己的存取日誌若會記查詢字串，`/play/v1/auth/callback` 不要記（裡面有一次性的 `code` 與 `state`）。伺服器的存取日誌每個請求重新判定位址，在讀到位址前就被拒的請求（例如 framing 錯誤）記對端位址，不會沿用同一條連線上前一個請求的用戶端。

對外部署時建議開 `play.rate_limits.enabled`，至少用 `turns_per_day` 當費用上限。所有區域的排隊共用一條計時器執行緒，不會隨排隊的回合增加。

### 營運端的資料義務（RFC-0004 §2.5、§2.12、§2.14）

程式已經做的：IPv6 以 `/64` 計位址、取不到位址時算同一個位址、`post_login_path` 的檢查、`Referrer-Policy`、`<data>` 以 `0700`／`0600` 寫入（世界存檔、玩家檔與 NPC 記憶也是）。下面是部署端要負責的事：

- **通道與位址**：對外的通道（tunnel）必須以它自己看到的對端位址設定，或附加 `X-Forwarded-For` 交給下一層；否則所有玩家共用一個位址（見上面的反向代理段落）。
- **存取紀錄**：通道與反向代理的存取紀錄不記查詢字串，也不記 cookie（`/play/v1/auth/callback` 的查詢字串有一次性的 `code`、`state`；cookie 是 session）。
- **送到模型服務的內容**：玩家的行動、對話歷史、NPC 記憶的召回內容與客服訊息，都會送到 `models.json` 設定的模型服務（以及客服人格所用的服務）。選擇服務時要看它的保存與使用條款，並告知玩家。
- **`<data>` 的備份**：備份含 Discord ID 對照（`players.json`）、session 雜湊、CSRF 金鑰（`secrets/play_key`）與祕密檔，也含共用世界的存檔、玩家檔與 NPC 記憶（`<data>/play/world/`），要與 `<data>` 同等保護（權限、加密、誰能讀）。保存期限要寫明；玩家的刪除請求（`delete-actions`）只作用在正式資料，**不涵蓋備份**，備份到期輪替後才會消失，隱私說明要照實告知。預設的同意說明（`DEFAULT_CONSENT_NOTICE`）已寫明備份依營運者的保存期保留、刪除不涵蓋備份，但沒有天數；自己寫 `notice` 的要把天數寫進去。`play.consent.version` 是設定裡的數字，伺服器不會從說明文字自己算版本：改了說明（預設或自己的）要自己把 `version` 加一，既有玩家才會重新回答；不加一的，已回答目前版本的人維持原回答、不會被重問。
- **隱私說明的範例**：給 `play.consent.notice` 或網站上的說明用，照自己的部署改（保存天數、備份期限、聯絡方式）。刪除之後還留著什麼要寫出來：

  ```text
  保存什麼：你送出的行動、得到的敘事、與客服的對話，以及角色的狀態。
  用途：讓你能接著玩。你同意的話，也會用來改善這個世界；不同意不影響遊玩。
  保存多久：行動、敘事與客服對話 30 天；備份最多再留 30 天。世界裡的 NPC 會一直記得你對他們說過的話，直到你要求刪除。
  模型用量：不論是否同意都會記，保存 400 天。記時間（只到小時）、區域、用途、模型和用量，不記玩家和內容。
  玩的人少時，仍可能看得出是誰。
  要求刪除：向客服提出。會刪掉你的行動、敘事、客服對話，以及 NPC 對你的記憶。
  刪除之後仍會留著：模型用量、你的 Discord 使用者 ID 與暱稱（用來認出同一位玩家）、角色（名字、外觀）、故事進度，
  你在哪一區見過哪些人（只有對方的名字，沒有對話內容），以及你在哪一區行動過（不含你說的話）。
  角色、故事進度與見過的人也要刪：請一併要求重置角色，之後要重新建立。
  ```

  世界包有 `items.yaml` 時，從換上那一包起多存三樣，說明要跟著改，並把 `play.consent.version` 加一：
  - 「保存什麼」加上：「你的錢和背包。行動編號保存一天，用來避免重複扣款，不含你寫的內容。」
  - 「刪除之後仍會留著」加上：「你的錢和背包，以及最近一天的行動編號。」要一起刪的，請他要求重置角色。

  只有 `foes.json` 時，只加行動編號（用途改寫成「用來避免同一個行動做兩次」）。
- **世界事件留著誰在哪一區行動過**：`world.json` 對每個提交的回合記一筆私人事件，成立個人旗標時再記一筆，內容是玩家 id、區域、旗標、世界時鐘的時間與回合序號，不含名稱與玩家寫的字，也不進任何回應或模型請求。全部玩家合計只留最新的 1000 筆，沒有天數期限，所以人少的伺服器會留很久。`delete-actions` 與 `reset` 都不清它；`reset` 之後玩家 id 不變，仍對得到同一位玩家。隱私說明要寫出來。
- **NPC 的記憶不隨回合紀錄到期**：NPC 記得玩家說過的話，是這個功能的目的。`action_retention_days`（預設 30 天）只清回合紀錄與對話歷史；NPC 記憶（含玩家原話）會一直留著，只有對那位玩家執行 `delete-actions` 才會清掉。隱私說明要寫出來；`play.consent.notice` 的預設文字已包含這一句與刪除之後還留著什麼，自己寫的說明請補上，並把 `play.consent.version` 加一，讓玩家重新看過。
- **刪除與重置的紀錄（`play.erasure_log`）**：每次完成的 `delete-actions` 與 `reset`，以及玩家撤回資料蒐集同意（同一位玩家一天只記第一次，以 UTC 計），由伺服器記一行到這個檔（只有 `player_id`、種類 `delete`／`reset`／`withdraw`、完成的時間，以及刪除與重置的操作識別碼 `operation`），供手動回退後重做。這個檔必須放在 `<data>` 與它的備份之外（設在 `<data>` 底下會拒絕啟動），權限比照 `<data>`（只有伺服器的使用者能讀寫；伺服器新建時是 `0600`）。啟動時會檢查：這個檔或它旁邊的 `.generation` 是連結、有別的名字（硬連結）或不是一般檔案，就拒絕啟動並說原因。Linux、macOS 上，別人進得去而且改得了它的目錄、這個檔或 `.generation` 時也拒絕（屬於別的使用者的也算，`root` 的不算）：確認沒有別人寫過之後，把它們改成屬於伺服器的使用者，目錄 `700`、檔案 `600`；只是別人讀得到這個檔時記一行提醒。往上的每一層目錄也要是伺服器的使用者或 `root` 的，而且別人改不了（像 `/tmp` 這種 sticky 目錄可以；路徑中間有連結時，連結所在的目錄與它指到的每一層都看），否則拒絕啟動並指出是哪一層：改得了上層目錄的人，可以把整個目錄換成他的，跟它自己是不是 `700` 無關。目錄本來就是 `700`（或在別人進不去的目錄底下）時，裡面檔案的權限不影響啟動。Windows 上伺服器不看權限，要自己確認。伺服器從啟動到停止都用啟動時打開的那個目錄：執行中把它搬走或換成別的，刪除、重置與撤回會回報未完成（換上去的目錄一個字都不寫），放回原處再執行一次，或重新啟動。用啟動腳本掛載時（`SEED_ERASURE`），由腳本在主機上檢查目錄，再告訴容器裡的伺服器這個目錄不必看（`SEED_ERASURE_CHECKED=/erasure`）。這句話只對紀錄檔直接放在 `/erasure` 裡時有效：設在別處（例如 `/tmp`，或 `/erasure` 底下的子目錄）時伺服器照樣檢查，並記一行；自己下 `docker compose` 時沒有這個值，伺服器照樣檢查。保存期不短於最長的備份保存期。它比備份先輪替或遺失時，回退會漏掉重做，而沒有任何檢查會發現。容器部署用選用的第四個掛載 `SEED_ERASURE` 給它一個不在 `<data>` 裡的目錄（見下面 Docker 的「刪除與重置紀錄的掛載」）。沒有設定時，伺服器每次啟動記一行提醒。同一個目錄還會有 `<檔名>.generation`：伺服器每次啟動、停止與記下一筆**之前**加一的數字，`<data>/play/generation.json` 存同一個數。`<data>` 裡的比較小，表示放回了較舊的備份，這時沒有帶 `--after-restore` 就拒絕啟動。`<data>` 裡沒有玩家、世界與回合紀錄時不是備份，而是重開的新世界：直接接著外面的數字往下算，紀錄檔不必換。所以伺服器對這個目錄（不只是這個檔）要能寫。**設了 `play.erasure_log`，而目錄不存在或寫不進去時，拒絕啟動**，並說是哪個目錄：容器少了 `SEED_ERASURE` 這個掛載就是這樣，所以每次啟動都要帶。啟動之後才壞的：停止時寫不進去記一行日誌，並失去這項檢查；刪除、重置與撤回時寫不進去，那個指令回報未完成，處理後再執行一次。
- **手動回退（從備份放回）**：只支援在伺服器停止時，放回同一時間的世界存檔、玩家檔與整個 `<data>`；只放回世界存檔（`<data>/play/world/`）而 `<data>/play/turns/` 較新時，伺服器拒絕啟動並指出那位玩家的回合紀錄檔（「file 3 of 12, by name, in <data>/play/turns」，不寫玩家 id），不改任何檔（啟動時先在記憶體裡核對回合紀錄與世界的提交標記，全部通過才寫回）。放回之後：
  1. 以 `seed-server … --after-restore <備份開始的時間>` 啟動一次（RFC 3339，例如 `2026-12-20T03:00:00Z`；需要 `play.erasure_log`）。伺服器在開始監聽之前完成三件事：使放回的所有 session 失效（玩家重新登入，登入時重新檢查成員資格）；丟掉放回的 `admin/inbox/` 與 `admin/taken/` 裡的指令（備份當下還沒取用的不再執行）；重新執行紀錄裡完成時間不早於備份開始時間的每一筆刪除、角色重置與同意撤回。重做的沿用原本那一筆的時間，不在 `play.erasure_log` 多記一行，所以先還原較舊的備份、再還原較新的備份，不會刪掉玩家在原本那次操作之後做的事。任何一筆做不到就拒絕啟動並說明（寫 `play.erasure_log` 的第幾行，不寫玩家 id）；放回的指令刪不掉，或 `admin/` 底下的目錄讀不到，也一樣拒絕。處理後**用同樣的選項**再啟動一次。這些工作全部做完之前，`<data>/play/restore.json` 會留著，不帶 `--after-restore` 的啟動一律拒絕，**給的時間與第一次不同也拒絕**（訊息寫出第一次給的時間，比到秒；給較晚的時間會漏掉兩個時間之間的刪除）；這個檔損毀或讀不到時一律拒絕，修好它，或重新放回整份備份。所以放回的舊指令不會被執行，刪除也不會漏掉重做。全部做完時，`<data>/play/restored.json` 記下是哪一份備份；之後再用同樣的時間啟動，伺服器只在日誌說「was done already」並照常啟動，不會重做。同一份備份**重新放回**時則會整個重做一次。`restore.json` 只在帶這個選項啟動過之後才有：放回備份後第一次啟動就忘了帶選項時，靠上面的 `.generation` 發現並拒絕啟動；沒有設 `play.erasure_log`、那個檔不在了，或備份之後伺服器是被強制終止、期間又沒有任何刪除、重置或撤回時，看不出來。
  2. **核對完之前不要讓玩家進來**：加上 `--restore-only`，伺服器做完第 1 步就結束，不監聽任何埠（結束碼 0 是全部做完；2 是沒有做完，處理後再執行同樣的指令）。核對資料沒問題，再用平常的指令啟動。不加這個選項時，第一次啟動做完重做就會開始服務，要先在反向代理擋住玩家。
  3. **啟動沒有成功時，先分清是哪一種**：
     - **重做沒有完成**：`<data>/play/restore.json` 還在，日誌說明卡在哪一步。處理後，用同樣的 `--after-restore <時間>` 再執行一次。
     - **重做完成了，只是健康檢查沒有通過**：`restore.json` 不在了，日誌有一行 `after a rollback: …`。這時可能已經有玩家進來。照一般的啟動失敗處理，用不帶 `--after-restore` 的指令啟動。這一版再帶同樣的時間也不會重做；**沒有 `restored.json` 的舊版會再重做一次，可能刪掉玩家剛做的事**。
  4. **還原前還沒回報完成的刪除與重置，要重新下一次指令。** 紀錄只在做完時才寫，所以指令回報 `delete_incomplete`／`reset_incomplete`、還沒有回覆，或 `play admin … unfinished` 列得出來的那幾筆，放回它們開始之前的備份之後，哪裡都沒有留下請求，伺服器不會重做。還原之前先執行 `unfinished` 把清單留下來；做完第 1 步之後，逐一再執行 `delete-actions` 或 `reset`。備份裡本來就帶著「開始了」的不必管，伺服器會自己做完。
  5. 之後的啟動不再帶 `--after-restore`。用 Docker 的啟動腳本時，加上 `--after-restore <備份開始的時間>`（Windows：`-AfterRestore`）就會做完這兩步（見「只帶一次的選項」）。
  6. 從外部登入一次，確認舊 session 是 `401`、被刪除的玩家資料仍是已刪除、被重置的角色仍是沒有角色。

## 已知限制

- **逾時的請求在工作結束前一直佔著名額。** 超過 `request_timeout_seconds` 的請求會立刻回 `504`，但 Python 的執行緒無法從外部停下，那份工作會在背景跑到結束（每個工具各有自己的大小與時間預算），在那之前一直佔著它的並行名額；同時逾時的請求一多，新請求就會拿到 `503`。這是骨架接受的限制；之後若要真正中止，得把工具改在可以終止的子行程裡跑。
- 收到 `SIGTERM` 時結束碼是 143（128 + 15），這是預期的。
- **遊玩 API 只能單一程序**：佇列、串流與限流的每分鐘視窗都在記憶體裡；重啟會作廢還沒提交的回合。逾時或取消的回合的模型呼叫會在背景跑到上游回應或傳輸逾時才結束（結果丟掉，不會提交），期間佔著模型呼叫的名額。存檔本身沒辦法中途停下：超過期限時回合顯示 `commit_unknown`，同區的下一回合等它存完；世界寫入時握著世界鎖，所以其他區的回合也會等它（從進入世界才開始計時，但執行池的名額在等待期間被佔著）。
- **遊玩 API 的客服不檢查名字**：它看不到其他玩家的資料。人格檔與公告由營運者撰寫，寫進去的名字客服會照用，所以不要在那裡寫玩家的名字。

## Docker

Linux 和 macOS 的啟動腳本需要主機上的 python3（建議 3.11 以上，只用標準庫）和同目錄的 check_server.py。容器健康後才用 O_NONBLOCK 開啟 token，在同一個檔案描述符核對類型、裝置與 inode，再讀取、驗證並計算指紋；即使中途被換成 FIFO 也不等待、不顯示內容。

映像只包伺服器與它用到的 SDK 套件（`theseed-core`、`-fs`、`-pack`、`-world`、`-llm`、`-memory`、`-session`、`-nexus`、`-mcp`），外加 MCP 工具要提供的範本與規格檔（放在映像裡的 `/opt/the-seed/checkout`）。自己的程式碼只從建置環境（這個倉庫）來，`server/Dockerfile.dockerignore` 只放行這些檔案。

從 PyPI 只拿建置後端 setuptools（`server/requirements-build.txt`）與 PyYAML、markdown-it-py、mdurl（`server/requirements.txt`；授權見 [`THIRD_PARTY.md`](../THIRD_PARTY.md)），都以版本與 SHA-256 釘住、用 `pip --require-hashes` 取得（PyYAML 列了 amd64 與 arm64 兩個 wheel 的雜湊）；套件不經建置隔離建置，所以不會另外抓任何東西，映像只從這些 wheel 安裝（`--no-index`）。

`compose.yaml` 設了 `pull_policy: never`：映像由啟動腳本從這個 checkout 建置，compose 絕不從 registry 拉一個同名的映像來跑。

- **基底**：`python:3.11-slim`，以多平台索引的 digest 釘住（amd64 與 arm64 同一個 digest）。
- **多階段**：第一階段把套件建成 wheel，第二階段只裝 wheel（`--no-index`），不留建置工具與原始碼。
- **非 root**：映像裡的使用者是 `10001:10001`；啟動腳本在 Linux 與 macOS 改用你自己的 uid／gid（有設 `SEED_UID`、`SEED_GID` 就用它們），所以 `/data` 裡的檔案（包括 token）是你的。
  - 容器絕不以 root 執行：兩者都不可以是 0，以 root 身分執行腳本時兩個都要設，否則停下。
  - Windows 腳本不用環境裡繼承來的 `SEED_UID`、`SEED_GID`，自己明確設定：有給 `-Uid`、`-Gid` 就用（同樣不可以是 0），沒給就是映像的 `10001:10001`。
  - 每一個都必須是 1 到 2147483647（Docker 接受的最大值）、只用 ASCII 數字、不以 0 開頭，一路比對到字串的最後（結尾的換行不算數字），而且和埠一起在檢查任何東西之前就檢查，不合的就拒絕（結束碼 2）：太大的值 Docker 要等到 `--protect-data` 已經改過 data 目錄之後才會拒絕。
  - 三支腳本呼叫 `docker compose` 時一律指定 `--env-file server/compose.env`，所以 `compose.yaml` 旁邊即使有 `.env` 也不會被讀（它可能把使用者設成 root，或換掉專案名稱）。
- **健康檢查**：`HEALTHCHECK` 每 30 秒問一次 `/health`，只有世界包稽核通過才算健康。它直接問容器 loopback 上的伺服器（`http.client`），從不經過容器環境變數裡的 proxy（docker 會把用戶端的 proxy 設定傳進容器）：proxy 既不能替一個沒在跑或不健康的伺服器說 `ok`，也不能讓健康的伺服器看起來不健康。

### 掛載與啟動

掛載規則寫在 `compose.yaml`：

| 容器內 | 來源（變數） | 模式 |
| :--- | :--- | :--- |
| `/packs` | `SEED_PACKS`：世界包根目錄 | 唯讀 |
| `/config` | `SEED_CONFIG`：可以放 `server.json`（鍵見上） | 唯讀 |
| `/data` | `SEED_DATA`：token（`secrets/token`），之後的存檔 | 可寫 |
| `/erasure`（選用） | `SEED_ERASURE`：`play.erasure_log` 所在的目錄（見下面「刪除與重置紀錄的掛載」） | 可寫；沒設就不掛 |

- 全部是長格式 bind、來源必須是已存在的絕對路徑（`bind.create_host_path: false`：Docker 不會替你建目錄），沒有任何 `../`。
- 容器本身的檔案系統唯讀、`/tmp` 是 tmpfs、capability 全部拿掉、`no-new-privileges`。
- 記憶體最多 512 MiB（不另外給 swap）。
- 行程與執行緒最多 512 個：每條連線一個，各區排隊共用一個計時器。`max_connections` 到 224 都夠；再往上要一起調高 `pids_limit`。
- 埠只發佈在主機的 `127.0.0.1`。

```bash
server/run_linux.sh  /path/to/packs /path/to/config /path/to/data      # 或設 SEED_PACKS、SEED_CONFIG、SEED_DATA
server/run_mac.sh    /path/to/packs /path/to/config /path/to/data
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data

server/run_linux.sh --protect-data /path/to/packs /path/to/config /path/to/data   # 先把 data 改成只有你能用，再啟動
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -ProtectData

server/run_linux.sh --after-restore 2026-12-20T03:00:00Z /path/to/packs /path/to/config /path/to/data   # 放回備份之後（見下）
server/run_linux.sh --after-restore 2026-12-20T03:00:00Z --restore-only /path/to/packs /path/to/config /path/to/data   # 只做完重做就結束，不服務任何人
server/run_linux.sh --accept-pack-change /path/to/packs /path/to/config /path/to/data                   # 世界包改過之後（見下）
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -AfterRestore 2026-12-20T03:00:00Z    # 或 -AcceptPackChange

server/run_linux.sh down          # 停止並移除容器（run_mac.sh down；Windows：run_windows.ps1 -Down）
```

三支腳本做同樣的事：

1. **先檢查三個掛載來源（設了 `SEED_ERASURE` 時是四個，見「刪除與重置紀錄的掛載」），缺的、不合規定的全部列出來後停下**（結束碼 2，什麼都不啟動）：
   - 每個都必須是絕對路徑（Windows 是磁碟機開頭的 `C:\…`）、不含 `..`、是已存在的目錄。
   - 路徑本身與它解析後（跟隨連結）的每一層都不可以有控制字元（U+0000 到 U+001F，或 U+007F）：shell 會把結尾的換行吃掉，讓同一個字串變成另一個目錄，其他控制字元（tab、ESC 等）在訊息裡也無法照原樣顯示（ESC 甚至能改寫終端機上的內容），所以拒絕時不印出那個路徑。
   - U+007F 也一起拒絕，它是剩下的那個 ASCII 控制字元，沒有目錄名稱需要它，而且 NTFS 允許它出現在名稱裡（U+0001 到 U+001F 則不允許），在 Windows 上它是唯一可能出現在最終路徑裡的控制字元。
   - **data 不可以在 packs 或 config 裡面，也不可以包含它們**（比的是每個目錄與它上面每一層目錄「是什麼」：Linux／macOS 用 `stat` 的裝置與 inode，Windows 用最終路徑上每一層的磁碟區序號與檔案 ID，不看路徑怎麼寫；連結、junction、8.3 短名、同一個目錄的另一個掛載點（bind mount）都算同一個；只比這些目錄，不看 packs 與 config 底下：把它們裡面的某個子目錄單獨另外掛載到別處、再把那個掛載點當成 data，腳本認不出來，不要這樣設定），不然容器可以經由可寫的 `/data` 改到唯讀的那兩個；這些都在任何權限變更之前。
2. **再檢查 data 目錄是不是只有你能讀寫**（見下）。
3. 映像不存在就從這個 checkout 建（`SEED_IMAGE` 可以改名字）。標籤是版本號，已經有的不會重建；更新 checkout 之後怎麼做見「升級」。
4. `docker compose up -d`。
5. 等健康檢查有結果：
   - 變成 healthy 才印出 token 的指紋與 token 檔的位置（`<data>/secrets/token`，自己去讀，當成 `Authorization: Bearer <token>` 送出）。
   - 沒有變成 healthy（`unhealthy`，或容器已經不在）就不顯示 token 的任何東西，只說伺服器的日誌在哪裡（伺服器可能拒絕了它的 token），結束碼 1。印出的是 `docker logs <容器 ID>`（已經結束的容器也看得到），在任何視窗都能直接貼。自己改用 `docker compose … logs` 時要先設 `SEED_PACKS`、`SEED_CONFIG`、`SEED_DATA`（隨便一個絕對路徑都可以），否則 compose 會因為缺變數而拒絕。

**只帶一次的選項**：`--after-restore <時間>`（放回備份之後，時間是那份備份開始的時間）與 `--accept-pack-change`（世界包改過之後）由腳本轉給伺服器，可以同時給。腳本先用帶選項的容器啟動（多加一個 `compose.options.yaml`），等到 healthy，表示該做的事都做完了，再用不帶選項的容器重新啟動一次：帶著選項的容器留著的話，之後每次重啟都會再做一遍。第二次啟動之前腳本會印一行提醒：這時被中斷，留下的容器還帶著選項，不要手動重啟它，改用不帶選項的同一個指令再執行一次。沒有變成 healthy 時不會接著啟動，結束碼 1；看日誌、處理好之後再執行一次同樣的指令（已經做完的重做不會再做一次）。`--after-restore` 可以再加 `--restore-only`（Linux、macOS 的腳本）：用一個不發佈任何埠、做完就移除的容器只做重做，然後結束，不啟動伺服器。Windows 請照下面自己下指令，把選項寫成 `--after-restore <時間> --restore-only`，並把 `up -d` 換成 `run --rm -T seed-server`。不用腳本、自己下 `docker compose` 時，等同於下面這幾步（要先 `export` 腳本會設的 `SEED_PACKS`、`SEED_CONFIG`、`SEED_DATA`、`SEED_UID`、`SEED_GID`，有用到時加 `SEED_ERASURE`；沒有 `SEED_ERASURE` 就拿掉 `-f server/compose.erasure.yaml`）：

```bash
export SEED_SERVER_OPTIONS="--after-restore 2026-12-20T03:00:00Z"
docker compose -f server/compose.yaml -f server/compose.erasure.yaml -f server/compose.options.yaml --env-file server/compose.env up -d
docker compose -f server/compose.yaml -f server/compose.erasure.yaml --env-file server/compose.env logs -f      # 等它開始監聽；Ctrl-C 只離開日誌
docker compose -f server/compose.yaml -f server/compose.erasure.yaml --env-file server/compose.env up -d        # 換成不帶選項的容器
```

Windows 版交給 Docker Desktop 的是每個掛載來源最終的路徑（從開啟的 handle 讀出：連結、junction、8.3 短名都解析掉，Windows 會丟掉的結尾句點與空白也去掉），檢查的、掛載的都是這個路徑，從不照原樣傳出去（Docker Desktop 照字面讀名字，`data.` 在那邊可能是另一個目錄），再轉成 `/c/…` 的形式；最終路徑含有控制字元、不在磁碟機上、或其中有名字以句點或空白結尾（Windows 與 Docker Desktop 讀法不同）就拒絕。

埠預設 8765，用 `SEED_PORT` 改：必須是 1 到 65535、只用 ASCII 數字、不以 0 開頭（沒設或是空的就是 8765），其他的值在檢查任何東西之前就拒絕（結束碼 2，`--protect-data` 也還沒改任何東西）：compose 會把 `0` 當成隨便一個空的埠、把 `080` 當成 80，其他的值則要等 data 目錄已經改過之後才拒絕。

停止模式不發佈任何埠，環境裡的 `SEED_PORT` 不管是什麼都換成一個佔位值，不影響停止。容器的 uid／gid 緊接在埠之後檢查（見上），同樣在檢查任何東西之前。

想先試試看：把 `kernel/runtime/examples/mistweir` 當成 packs 掛進去，`/health` 就會是 `ok`。

### 刪除與重置紀錄的掛載（`SEED_ERASURE`，選用）

`play.erasure_log` 必須在 `<data>` 與它的備份之外（RFC-0004 §2.5；設在 `<data>` 底下伺服器拒絕啟動），所以不能放在 `/data`。容器部署時另外給它一個主機目錄：

```bash
mkdir -m 700 /srv/seed/erasure                       # 在 data 之外，也不在 data 的備份範圍裡
SEED_ERASURE=/srv/seed/erasure server/run_linux.sh /path/to/packs /path/to/config /path/to/data
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -Erasure C:\seed\erasure   # 或設 SEED_ERASURE
```

`server.json` 的 `play` 寫容器裡的路徑：

```json
"play": { "enabled": true, "erasure_log": "/erasure/erasure.log" }
```

- **選用**：`SEED_ERASURE` 沒設或是空的，腳本完全不看它，compose 只讀 `compose.yaml`，跟沒有這個功能時一模一樣。有設時腳本把 `compose.erasure.yaml` 接在 `compose.yaml` 後面交給 compose（`-f compose.yaml -f compose.erasure.yaml`），它只加一個掛載：主機的 `SEED_ERASURE` 可寫地掛到 `/erasure`（長格式 bind、`create_host_path: false`）。
- **檢查比照 data**：必須是已存在的目錄、絕對路徑（Windows 是 `C:\…`）、不含 `..`、路徑與解析後的每一層都沒有控制字元；缺的或不合的和另外三個一起列出，什麼都不啟動（結束碼 2）。
- **不可以在 data 裡，data 也不可以在它裡面**（同一個目錄也算），也不可以和 packs、config 重疊（可寫的掛載不能在唯讀的裡面或包含它）；比的是目錄「是什麼」（裝置與 inode，Windows 是磁碟區序號與檔案 ID），經過連結、junction 指到 data 裡面的一樣拒絕。這些都在任何權限變更之前。
- **權限比照 data**：Linux／macOS 上擁有者必須是容器的使用者（腳本預設是你，或 `SEED_UID`；伺服器以這個身分寫紀錄），不是就拒絕並印出 `chown` 指令（`--protect-data` 不改擁有者）；權限必須是只有它能用（`0700`；macOS 的 ACL 一樣看），不是就拒絕並印出 `chmod 700 '<目錄>'`，加 `--protect-data` 時和 data 一樣小心地替它改（改的是檢查過的那個目錄本身）。Windows 上它本身不可以是 junction 或連結，擁有者是你、`SYSTEM` 或 `Administrators`，ACL 只有這三者能讀寫，否則拒絕並印出 `icacls` 指令，`-ProtectData` 在修完 data 之後以同樣方式修它。目錄裡已有的檔案（紀錄與 `.generation`）也要符合同樣的條件：自己另外開放給別人的檔案會被拒絕並印出它的 `icacls` 指令，`-ProtectData` 不替你執行，因為寫得進去的人能讓回退刪掉玩家的資料，要先確認沒有別人改過。
- **自己下 `docker compose` 時**：沒有腳本先檢查，容器裡的伺服器會自己看擁有者與權限，不合就拒絕啟動。Docker Desktop（Windows、macOS）在容器裡顯示的權限可能不是主機上的，因此擋住沒有問題的目錄：先照上一條在主機上確認，再 `export SEED_ERASURE_CHECKED=/erasure`（PowerShell 是 `$env:SEED_ERASURE_CHECKED = "/erasure"`；值是目錄在容器裡的路徑，以前的 `1` 不再有效）後啟動，`play.erasure_log` 要直接放在 `/erasure` 裡。
- **保存期與備份分開**：這個目錄不要放進 `<data>` 的備份，也不要和 `<data>` 一起輪替；紀錄的保存期不短於 `<data>` 最長的備份保存期（見「營運端的資料義務」），否則從較舊的備份回退時 `--after-restore` 會漏掉重做，而沒有任何檢查會發現。它和 `<data>` 一樣要保護（裡面有 `player_id`）。
- 手動回退後的 `--after-restore` 也要在同樣的掛載下執行（伺服器要讀得到 `/erasure/erasure.log`）：`SEED_ERASURE=/srv/seed/erasure server/run_linux.sh --after-restore 2026-12-20T03:00:00Z /path/to/packs /path/to/config /path/to/data`。

### data 目錄權限

**data 目錄必須只有你能讀寫。** token 放在 data 裡。容器裡的 token 是 0600、所在目錄 0700，但那是容器裡的權限：在 Docker Desktop for Windows 上，容器寫出的檔案在主機上直接沿用資料夾的存取清單（ACL），資料夾開放給誰，token 就開放給誰（實測過 `Everyone` 完全控制）。

反過來，伺服器不會因為掛載而拒絕自己的 token：在一台 Windows 主機的 Docker 上實測四次（第一次啟動、`docker restart`、再跑一次啟動腳本、`-Down` 之後再啟動），容器裡的 token 都是 `10001:10001`、`0600`，所在目錄 `0700`，每次都沿用同一個 token。

這四次實測早於伺服器也檢查 data 目錄本身：容器裡的 `/data` 本身在那樣的掛載下顯示成什麼擁有者與權限，還沒有實測過；若它不是伺服器的使用者的、或開放給群組或其他人，伺服器會停下，那一行說的是把 data 目錄改成只有它能用。

所以啟動前會先檢查：

#### Linux／macOS

data 目錄的權限若讓群組或其他人能進入或讀取（`mode & 077` 不是 0），就拒絕啟動，結束碼 2，並印出修正它的那一行：`chmod 700 '<data>'`。

只有 `ls -ld` 確實顯示成私有的目錄權限（群組與其他人的每一格都是 `-`，只有 `S`、`T` 例外，它們不讓任何人進來）才算私有，其他一律當成開放：`ls` 失敗或什麼都沒印、看不出權限（`d?????????`）、不是目錄的權限都一樣；裝置與 inode 的比對、macOS ACL 項目的判讀也都由腳本自己做，不經過 `grep`、`head`、`sed`，讀不到的 ACL（`ls -le` 失敗或什麼都沒印）一樣當成會讓別人進來。

加 `--protect-data` 時腳本自己先執行這一行再啟動：改的是檢查過的那個目錄本身（在一個以它為工作目錄的子 shell 裡對 `.` 執行，先確認它的裝置與 inode 就是重疊檢查時的那一個），改完之後它的名字還必須指到它（掛載是照名字掛的）；中途被換成連結或另一個目錄，就不改、不啟動並回報。

macOS 的存取控制清單（ACL）可以讓別人進來而 mode 看不出來：`run_mac.sh` 遇到 data 目錄的 ACL 有允許項目（`ls -le` 看得到；只有拒絕項目的不算，例如家目錄底下資料夾常見的 `everyone deny delete`）也拒絕啟動，修正指令是：

```bash
chmod -N '<data>' && chmod 700 '<data>'
```

`--protect-data` 用同樣小心的方式執行它；`secrets` 目錄或裡面的任何東西（token、`play_key`、Discord 憑證、客服人格檔與其他檔）有這樣的 ACL 則永遠不修復，印出刪除出問題那個的指令：`secrets` 目錄是 `rm -rf '<data>/secrets'`，只是 token 則是 `rm -rf '<data>/secrets/token'`（其餘檔案留著，見「token」），別的檔案一樣各刪各的，內容要用複製放回去（搬移會把原來的 ACL 一起帶過來）；目錄整個刪掉時 `play_key`、Discord 憑證與客服人格檔也一起沒了，要放回去，Discord 憑證可能被別人讀過時要到 Discord 輪替（`--protect-data` 也一樣拒絕）。

在看任何 ACL 之前，Linux 與 macOS 的腳本都先確認 `secrets` 是目錄、token 是一般檔案，而且兩者都不是連結：連結（不管指到哪裡，或哪裡都沒指到）、FIFO、裝置、目錄都一樣拒絕，印出刪除出問題那個的指令（目錄，或只是 token 檔；`--protect-data` 也一樣），所以連結指到的東西從不被判斷、打開或修改，FIFO 也從不被打開。

`secrets` 或裡面的目錄若列不出來或進不去（例如權限是 `0111`），腳本不會當成空的，會指出是哪一個並停下，結束碼 2。

Linux 的 ACL 給別人的權限不會超過 mode 的群組欄位（mask）所顯示的，所以只看 mode 就夠了。

#### Windows

先看 data 目錄本身、`secrets` 目錄與裡面的每一個東西是不是 junction 或連結（任何 reparse point 都拒絕，它指到哪裡都不讀也不改），再看它們的擁有者是不是你、`SYSTEM` 或 `Administrators`（擁有者不管存取清單怎麼寫都能讓別人進來），不是就拒絕。

腳本檢查的是允許項（Allow），不會用明確拒絕（Deny）抵銷它。即使其他帳號實際讀寫都被拒絕，只要仍列有下述權限的允許項，就會擋下。請移除多餘的允許項，不要刪除拒絕項。這也適用於刪除紀錄目錄及其內容；上層目錄則檢查能替換目錄的允許項。

接著看它們的 ACL：data 目錄若有任何允許項目讓你、`SYSTEM`、`Administrators` 以外的人讀取或修改（讀、寫、附加、刪除或刪除子項目、改存取清單或擁有者；只能寫的也算；`Everyone`、`Users`、`Authenticated Users` 等等；繼承來的、只套用到之後建立的檔案的也算），就拒絕啟動，結束碼 2，並印出修正它的指令：

```powershell
icacls '<data>' /inheritance:r /grant:r '*<你的 SID>:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
```

（腳本印出的指令都是給 PowerShell 貼的，路徑一律用單引號：雙引號裡的 `$` 會被展開，`"<data>\secrets\$old"` 會變成 `secrets` 目錄本身。檔名裡的單引號寫兩次；視窗顯示不出來的字元寫成 `[char]0x....`。自己打指令時也請用單引號。）

（用 SID 而不是帳戶名稱，任何語言的 Windows 都能用；資料夾裡已經有的檔案會跟著改用新的繼承）。

加 `-ProtectData` 時腳本自己執行這一道指令，只改 data 目錄，而且只在它仍是檢查過的那個目錄時才改：它的身分（磁碟區序號與檔案 ID，開的是目錄本身，junction 一律不跟隨）在看它的任何東西之前就先讀好，而且必須與重疊檢查時的相同；`icacls` 之前與之後都要再等於它，`icacls` 之前也再看一次擁有者。中途換成另一個目錄或 junction、或擁有者被換掉，都拒絕並回報。

`secrets` 裡的檔案要一個一個看，因為上層目錄鎖住還不夠：Windows 預設讓一般帳號略過目錄的檢查，只要檔案本身允許就能直接用完整路徑打開；而在同一個磁碟區裡**搬移**進來的檔案，會保留它在原處的存取清單。所以祕密檔請用複製或直接在那裡建立。`<data>` 其他檔案腳本不逐一檢查（可能有幾萬個）：放回備份時同樣用複製；已經用搬的，就在 `<data>` 只有你能用之後執行 `icacls '<data>\play' /reset /T`，讓裡面的檔案改為繼承 `<data>` 的存取清單。

`secrets` 目錄或裡面的任何東西若是外露（同樣的允許項目）或擁有者不是那三者之一，永遠不會自動修復：出問題的是 `secrets` 目錄就印出刪除目錄的指令，只是其中的檔案就各印一行刪那個檔：

```powershell
Remove-Item -LiteralPath '<data>\secrets' -Recurse -Force
Remove-Item -LiteralPath '<data>\secrets\token' -Force
```

（依情況擇一；別的檔案是同樣的第二行，換成它的檔名。Discord 憑證要先到 Discord 輪替；`play_key` 不必放回去，下次啟動會重做，但不會撤銷既有登入；要讓玩家重新登入，另用 `revoke-sessions` 撤銷該玩家的登入。）下次啟動會重新產生一個只有你能用的 token（`-ProtectData` 也一樣拒絕）；刪掉目錄時裡面其它的檔（`play_key`、Discord 憑證、客服人格檔）一起消失，要放回去，Discord 憑證可能被別人讀過時要到 Discord 輪替。

### 停止

`run_linux.sh down`、`run_mac.sh down`、`run_windows.ps1 -Down` 執行：

```bash
docker compose -f server/compose.yaml --env-file server/compose.env down --remove-orphans
```

compose 檔裡三個掛載變數是必填的，直接下 `docker compose down` 會因為沒設定它們而失敗；停止模式會自己給它們一個值（停止時不掛載任何東西，所以不必是真的目錄），三個目錄就算已經刪掉了也停得下來。

停止時伺服器最多等 120 秒，讓進行中的存檔、換區與保留期清理寫完才關閉世界（見「遊玩 API」的回合一項）。compose 檔設了 `stop_grace_period: 130s`，`docker stop` 與 `docker compose down` 會先等 130 秒才強制結束容器（Docker 預設只等 10 秒）；啟動腳本的 `down` 不另設逾時，沿用這個值。自己下 `docker stop` 時不要用 `-t` 給更短的時間。被強制結束時資料不會壞（原子寫入；下次啟動依提交標記判定、修補換區意圖），只是那些寫入要等下次啟動才收尾。

### Windows PowerShell 5.1

輸出被轉向時（例如從別的程式或遠端執行），5.1 會把原生指令寫到 stderr 的每一行變成錯誤紀錄，在 `$ErrorActionPreference = "Stop"` 之下第一行就會讓腳本中止；docker 的建置與 compose 進度、還有「No such image」都寫在 stderr。

所以 `run_windows.ps1` 的每一個原生指令（docker、icacls）都經過 `Invoke-Native`／`Get-NativeOutput`：只在那一次呼叫改用 `Continue`，stderr 照原文印出，成功與否只看結束碼；`Stop` 只留給 PowerShell 自己的 cmdlet。

### 啟動腳本測試

`server/tests/test_run_scripts.py` 用一個假的 `docker`（照真的 docker 的方式寫 stderr、照測試指定的結束碼結束）跑三支腳本：

- 缺掛載。
- 路徑規則（相對路徑、`..`、data 與 packs／config 重疊，含經由連結、junction 或 bind mount 的）。
- 選用的 `SEED_ERASURE`：沒設或空的只用 `compose.yaml`；合格時加上 `compose.erasure.yaml`；缺的、相對路徑、`..`、控制字元、在 data 裡、data 在它裡面、與 packs／config 重疊、連結（Linux／macOS 掛的是它指到的目錄，Windows 的 junction 拒絕）、擁有者不是容器使用者、權限外露（含 `--protect-data`／`-ProtectData` 修正）；停止模式不看它。
- `compose.yaml` 旁的 `.env` 不被讀。
- 容器的 uid／gid（root、0、Windows 繼承來的環境變數）。
- data 權限（Linux／macOS 的 mode，Windows 的 ACL：讀取與修改、已經存在的 `secrets` 目錄與 token、junction、擁有者、可能外洩的 token，含 `-ProtectData` 之後資料夾裡原有的檔案）。
- 建置與啟動的順序和參數。
- 建置或啟動失敗。
- 不健康。
- 停止模式（三個目錄都刪掉了也一樣）。

Windows 上用 `powershell.exe`（5.1）跑，有安裝 `pwsh` 也跑一次；CI 的三個平台都會跑它。

### 從主機檢查

起來之後可以從主機檢查一遍（只用標準庫，`--port` 預設 8765）：

```bash
python server/check_server.py --token-file <data>/secrets/token
```

會問 `/health`、確認沒帶 token 的請求被拒（這兩步沒照預期就停下，不會把 token 送給埠上的其他東西）、開一個 session、列出工具、驗證 `zones/zone-001`，全部照預期才是結束碼 0。

token 走的是明文的 HTTP，所以 `--host`（預設 `127.0.0.1`）必須是 loopback 位址，而且照寫出來的字面判斷：`127.0.0.0/8` 或 `::1`（含 IPv4 對應的 `::ffff:127.x.y.z`，可以加一對方括號）；名稱一律不查（`localhost` 也一樣），所以不算。

其他的值在讀 token 檔、查詢任何名稱、開任何連線之前就拒絕（結束碼 2），除非另外給 `--allow-remote`。

CI 的 docker 工作就是這樣檢查映像的，另外也確認缺掛載來源與 data 開放給別人時都不會啟動，最後刪掉三個目錄再用 `run_linux.sh down` 停止。

## 測試

```bash
python server/seed-server/tests/test_server.py
python server/seed-server/tests/test_play.py
python server/seed-server/tests/test_play_review.py
python server/seed-server/tests/test_play_additions.py
python server/seed-server/tests/test_play_names.py
python server/seed-server/tests/test_play_align.py
python server/seed-server/tests/test_play_amend.py
python server/seed-server/tests/test_play_security.py
python server/seed-server/tests/test_play_clock.py
python server/seed-server/tests/test_play_crowd.py
python server/seed-server/tests/test_play_usage.py
python server/seed-server/tests/test_play_round7.py
python server/seed-server/tests/test_play_waiting.py
python server/seed-server/tests/test_play_round8.py
python server/seed-server/tests/test_play_unfinished.py
python server/tests/test_run_scripts.py
```

全部離線，伺服器在測試行程裡綁 `127.0.0.1` 的隨機埠：token 的產生（兩個同時第一次啟動也只有一個）與私有檢查、每條路由的認證、健康檢查的語意、`501`、大小／型別／長度的拒收、session 的規則、並行與逾時、連線上限，以及與 stdio 逐位元組相同的回答。`test_play.py` 測遊玩 API：假的 Discord、假的模型（可控制回應與時間），兩位玩家兩個區域，涵蓋 RFC-0004 §5 的驗收案例；`test_play_review.py` 是重啟與長時間運作的情況（重啟與提交標記、公告、紀錄上限、限流、背景執行緒、期限、串流、保存期限、登入）；`test_play_additions.py` 是追加功能與營運 CLI；`test_play_align.py` 對照合併後的 RFC-0004（啟動必檢、登出、提交標記與玩家狀態、隔離的順序、終態先落盤）；`test_play_amend.py` 是給場景客戶端的部分（RFC-0004 §2.15～§2.17；`client_turn_id`、`X-Seed-View` 對每一個端點、`passages` 的保存與恢復、`here`、`return_to`、`/npcs` 與 `publicly_known`；新增端點沒有寫進它的表就會失敗）；`test_play_security.py` 是隔離與輸入檢查（玩家之間的隔離：每一種模型請求與每一個 `GET` 的回應，新增呼叫模型的地方或讀取路由沒有寫進清單就會失敗；名字不影響別人的回合、作廢與退還的上限、暫存檔、登入、世代數、開場卡）；`test_play_names.py` 用 `tests/name-cases.json`（網頁客戶端案例檔的權威版本）測角色名規則，並在有兩個 Python 版本時比對每個碼位的判斷相同。不連任何網路。SDK 這邊的 `sdk/python/tests/test_import_direction.py` 另外檢查 SDK 沒有任何模組 import 伺服器或伺服器的依賴。
