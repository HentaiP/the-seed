# The Seed server（`seed-server`）

一個骨架：把 `theseed.mcp` 的工具以 **MCP over HTTP**（Streamable HTTP，回應一律是 `application/json`）提供給一個受信任的世界包根目錄。遊玩 API（`/play`）與素材（`/assets`）先保留路由、回 `501`，介面留給 RFC。SDK 不依賴這裡的任何東西；伺服器依賴 SDK（`theseed-core`、`theseed-fs`、`theseed-pack`、`theseed-mcp`），本身沒有第三方依賴。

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
├── Dockerfile  Dockerfile.dockerignore  compose.yaml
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
- `--config FILE`：JSON 設定檔，鍵只能是 `host`、`port`、`max_body_bytes`、`max_concurrency`、`max_connections`、`request_timeout_seconds`、`read_timeout_seconds`、`max_sessions`、`session_idle_seconds`、`health_cache_seconds`、`health_timeout_seconds`、`allowed_origins`；其他鍵一律拒收。命令列選項優先於設定檔。
- `SIGTERM`、`SIGINT`、`SIGHUP`（Windows 是 Ctrl+Break）：不再接新請求，正在跑的跑完，結束碼 128 + 訊號編號。啟動失敗（根目錄不能用、token 檔壞了或不是私有的、設定不對）是 stderr 一行、結束碼 2。

## 路由

| 路由 | 認證 | 行為 |
| :--- | :--- | :--- |
| `POST /mcp` | 要 | JSON-RPC。`initialize` 成功時回 `Mcp-Session-Id`；其餘請求都要帶它（沒帶 400、不認得或已結束 404），帶了 `MCP-Protocol-Version` 就必須是這個 session 協商出來的版本（否則 400）。只有通知或回應時是 `202`。 |
| `DELETE /mcp` | 要 | 結束 `Mcp-Session-Id` 指名的 session。 |
| `GET /mcp` | 要 | `405`：本伺服器不開事件串流。 |
| `GET /health` | 不要 | 「這個伺服器能提供一個有效的世界包」：世界包根目錄以 strict 稽核通過才是 `200 ok`，否則 `503 fail`。根目錄裡一個區域都沒有也是 `fail`，這是刻意的：沒有任何東西可以提供。本文就這兩個字，不透露其他任何東西（只多一個 `Age` 標頭：那次稽核到現在的秒數）。結果最多每 `health_cache_seconds` 秒算一次，同時只算一次；稽核和其他請求一樣要佔一個並行名額（沒有空的就沿用上一次的結果），最多等 `health_timeout_seconds`（預設 5 秒），等不到就回上一次的結果，還沒有任何結果時是 `fail`。 |
| `/play`、`/assets` | 要 | `501`，一行說明：這兩組 API 還是開放中的 RFC。 |

## 認證與限制

### token

第一次啟動時產生（`secrets.token_urlsafe(32)`），先完整寫進一個暫存檔，再以「名稱還沒被占用才成立」的方式發布成 `<data>/secrets/token`（`SaveRoot.publish`：POSIX 是硬連結，Windows 是不取代任何東西的改名）：兩個伺服器同時在新的 data 目錄第一次啟動，只有一個的 token 成立，另一個讀回那一個。

之後每次啟動沿用，但只在它仍是私有的時候（`SaveRoot.read_private`）：

- POSIX 上 token 與 `secrets` 目錄都屬於伺服器的使用者、群組與其他人沒有任何權限（`mode & 077` 為 0）。
- Windows 上都屬於目前使用者，存取清單沒有讓你、`SYSTEM`、`Administrators` 以外的人讀取或修改的允許項目。

不是私有的就不啟動（結束碼 2），那一行說出哪裡不私有，以及這個 token 可能已經被別人讀過或換掉、不可以再用：刪掉 data 底下的 `secrets` 目錄（裡面只有 token），下次啟動會重新產生一個私有的；它不會叫你把那個 token 改回私有後繼續用（不私有的是 `secrets` 目錄時，只刪 token 也還是會停在這裡，所以要刪整個目錄），也不印 token。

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
- **日誌**：每個請求只記用戶端位址、方法、路由（`/mcp`、`/health`、`/play`、`/assets` 或 `(other)`）與狀態碼，從不記原本送來的請求目標——查詢字串或路徑裡可能有誤放的 token。
  - 處理請求時出了意料外的錯（程式的錯，不是它自己的拒絕）：還沒開始回答就回 `500 internal error: the request could not be answered`，已經開始回答就直接關閉連線，伺服器照常服務；日誌只寫一行，說路由與例外的型別，從不印 traceback，也不印例外的訊息（兩者都可能引用到請求的內容），stderr 也不會有別的東西。
  - 工具或方法在 JSON-RPC 裡出錯，回答和 stdio 傳輸完全一樣（`-32603` 加例外的型別），但不像 stdio 那樣把 traceback 寫到 stderr（這裡的 stderr 就是伺服器的日誌），只記一行 `a JSON-RPC call failed: <型別>`。
- **連線與 session**：同時最多 `max_connections` 條連線（多的直接關閉）與 `max_sessions` 個 session（閒置超過 `session_idle_seconds` 的會被結束）。

## 已知限制

- **逾時的請求在工作結束前一直佔著名額。** 超過 `request_timeout_seconds` 的請求會立刻回 `504`，但 Python 的執行緒無法從外部停下，那份工作會在背景跑到結束（每個工具各有自己的大小與時間預算），在那之前一直佔著它的並行名額；同時逾時的請求一多，新請求就會拿到 `503`。這是骨架接受的限制；之後若要真正中止，得把工具改在可以終止的子行程裡跑。
- 收到 `SIGTERM` 時結束碼是 143（128 + 15），這是預期的。
- **shell 啟動腳本讀 token 用的是普通的 open：** 如果 data 目錄裡的行程在檢查之後、打開之前把 token 換成 FIFO，腳本會停在打開它那裡一直等（不會讀到或顯示任何東西）。

## Docker

映像只包伺服器與它用到的 SDK 套件（`theseed-core`、`-fs`、`-pack`、`-nexus`、`-mcp`），外加 MCP 工具要提供的範本與規格檔（放在映像裡的 `/opt/the-seed/checkout`）。自己的程式碼只從建置環境（這個倉庫）來，`server/Dockerfile.dockerignore` 只放行這些檔案。

從 PyPI 只拿兩樣東西：建置後端 setuptools（`server/requirements-build.txt`）與 PyYAML（`server/requirements.txt`），都以版本與 SHA-256 釘住、用 `pip --require-hashes` 取得（PyYAML 列了 amd64 與 arm64 兩個 wheel 的雜湊）；套件不經建置隔離建置，所以不會另外抓任何東西，映像只從這些 wheel 安裝（`--no-index`）。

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
| `/data` | `SEED_DATA`：token（`secrets/token`），之後的存檔 | **唯一可寫** |

- 全部是長格式 bind、來源必須是已存在的絕對路徑（`bind.create_host_path: false`：Docker 不會替你建目錄），沒有任何 `../`。
- 容器本身的檔案系統唯讀、`/tmp` 是 tmpfs、capability 全部拿掉、`no-new-privileges`。
- 記憶體最多 512 MiB（不另外給 swap）。
- 行程與執行緒最多 256 個（預設的 64 條連線加 4 個工作執行緒之外還有餘裕；把 `max_connections` 調到兩百以上就要一起調高 `pids_limit`）。
- 埠只發佈在主機的 `127.0.0.1`。

```bash
server/run_linux.sh  /path/to/packs /path/to/config /path/to/data      # 或設 SEED_PACKS、SEED_CONFIG、SEED_DATA
server/run_mac.sh    /path/to/packs /path/to/config /path/to/data
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data

server/run_linux.sh --protect-data /path/to/packs /path/to/config /path/to/data   # 先把 data 改成只有你能用，再啟動
powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -ProtectData

server/run_linux.sh down          # 停止並移除容器（run_mac.sh down；Windows：run_windows.ps1 -Down）
```

三支腳本做同樣的事：

1. **先檢查三個掛載來源，缺的、不合規定的全部列出來後停下**（結束碼 2，什麼都不啟動）：
   - 每個都必須是絕對路徑（Windows 是磁碟機開頭的 `C:\…`）、不含 `..`、是已存在的目錄。
   - 路徑本身與它解析後（跟隨連結）的每一層都不可以有控制字元（U+0000 到 U+001F，或 U+007F）：shell 會把結尾的換行吃掉，讓同一個字串變成另一個目錄，其他控制字元（tab、ESC 等）在訊息裡也無法照原樣顯示（ESC 甚至能改寫終端機上的內容），所以拒絕時不印出那個路徑。
   - U+007F 也一起拒絕，它是剩下的那個 ASCII 控制字元，沒有目錄名稱需要它，而且 NTFS 允許它出現在名稱裡（U+0001 到 U+001F 則不允許），在 Windows 上它是唯一可能出現在最終路徑裡的控制字元。
   - **data 不可以在 packs 或 config 裡面，也不可以包含它們**（比的是每個目錄與它上面每一層目錄「是什麼」：Linux／macOS 用 `stat` 的裝置與 inode，Windows 用最終路徑上每一層的磁碟區序號與檔案 ID，不看路徑怎麼寫；連結、junction、8.3 短名、同一個目錄的另一個掛載點（bind mount）都算同一個；只比這些目錄，不看 packs 與 config 底下：把它們裡面的某個子目錄單獨另外掛載到別處、再把那個掛載點當成 data，腳本認不出來，不要這樣設定），不然容器可以經由可寫的 `/data` 改到唯讀的那兩個；這些都在任何權限變更之前。
2. **再檢查 data 目錄是不是只有你能讀寫**（見下）。
3. 映像不存在就從這個 checkout 建（`SEED_IMAGE` 可以改名字）。
4. `docker compose up -d`。
5. 等健康檢查有結果：
   - 變成 healthy 才印出 token 的指紋與 token 檔的位置（`<data>/secrets/token`，自己去讀，當成 `Authorization: Bearer <token>` 送出）。
   - 沒有變成 healthy（`unhealthy`，或容器已經不在）就不顯示 token 的任何東西，只說伺服器的日誌在哪裡（伺服器可能拒絕了它的 token），結束碼 1。

Windows 版交給 Docker Desktop 的是每個掛載來源最終的路徑（從開啟的 handle 讀出：連結、junction、8.3 短名都解析掉，Windows 會丟掉的結尾句點與空白也去掉），檢查的、掛載的都是這個路徑，從不照原樣傳出去（Docker Desktop 照字面讀名字，`data.` 在那邊可能是另一個目錄），再轉成 `/c/…` 的形式；最終路徑含有控制字元、不在磁碟機上、或其中有名字以句點或空白結尾（Windows 與 Docker Desktop 讀法不同）就拒絕。

埠預設 8765，用 `SEED_PORT` 改：必須是 1 到 65535、只用 ASCII 數字、不以 0 開頭（沒設或是空的就是 8765），其他的值在檢查任何東西之前就拒絕（結束碼 2，`--protect-data` 也還沒改任何東西）：compose 會把 `0` 當成隨便一個空的埠、把 `080` 當成 80，其他的值則要等 data 目錄已經改過之後才拒絕。

停止模式不發佈任何埠，環境裡的 `SEED_PORT` 不管是什麼都換成一個佔位值，不影響停止。容器的 uid／gid 緊接在埠之後檢查（見上），同樣在檢查任何東西之前。

想先試試看：把 `kernel/runtime/examples/mistweir` 當成 packs 掛進去，`/health` 就會是 `ok`。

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

`--protect-data` 用同樣小心的方式執行它；`secrets` 目錄或 token 有這樣的 ACL 則永遠不修復，只印出刪除 `secrets` 目錄的指令 `rm -rf '<data>/secrets'`（`--protect-data` 也一樣拒絕）。

在看任何 ACL 之前，Linux 與 macOS 的腳本都先確認 `secrets` 是目錄、token 是一般檔案，而且兩者都不是連結：連結（不管指到哪裡，或哪裡都沒指到）、FIFO、裝置、目錄都一樣拒絕，印出同一道刪除 `secrets` 目錄的指令（`--protect-data` 也一樣），所以連結指到的東西從不被判斷、打開或修改，FIFO 也從不被打開。

Linux 的 ACL 給別人的權限不會超過 mode 的群組欄位（mask）所顯示的，所以只看 mode 就夠了。

#### Windows

先看 data 目錄本身、`secrets` 目錄與 token 檔是不是 junction 或連結（任何 reparse point 都拒絕，它指到哪裡都不讀也不改），再看 data、`secrets`、token 的擁有者是不是你、`SYSTEM` 或 `Administrators`（擁有者不管存取清單怎麼寫都能讓別人進來），不是就拒絕。

接著看它們的 ACL：data 目錄若有任何允許項目讓你、`SYSTEM`、`Administrators` 以外的人讀取或修改（讀、寫、附加、刪除或刪除子項目、改存取清單或擁有者；只能寫的也算；`Everyone`、`Users`、`Authenticated Users` 等等；繼承來的、只套用到之後建立的檔案的也算），就拒絕啟動，結束碼 2，並印出修正它的指令：

```powershell
icacls "<data>" /inheritance:r /grant:r "*<你的 SID>:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
```

（用 SID 而不是帳戶名稱，任何語言的 Windows 都能用；資料夾裡已經有的檔案會跟著改用新的繼承）。

加 `-ProtectData` 時腳本自己執行這一道指令，只改 data 目錄，而且只在它仍是檢查過的那個目錄時才改：它的身分（磁碟區序號與檔案 ID，開的是目錄本身，junction 一律不跟隨）在看它的任何東西之前就先讀好，而且必須與重疊檢查時的相同；`icacls` 之前與之後都要再等於它，`icacls` 之前也再看一次擁有者。中途換成另一個目錄或 junction、或擁有者被換掉，都拒絕並回報。

`secrets` 目錄或 token 檔若是外露（同樣的允許項目）或擁有者不是那三者之一，永遠不會自動修復：印出刪除 `secrets` 目錄的指令：

```powershell
Remove-Item -LiteralPath "<data>\secrets" -Recurse -Force
```

下次啟動會重新產生一個只有你能用的 token（`-ProtectData` 也一樣拒絕）。

### 停止

`run_linux.sh down`、`run_mac.sh down`、`run_windows.ps1 -Down` 執行：

```bash
docker compose -f server/compose.yaml --env-file server/compose.env down --remove-orphans
```

compose 檔裡三個掛載變數是必填的，直接下 `docker compose down` 會因為沒設定它們而失敗；停止模式會自己給它們一個值（停止時不掛載任何東西，所以不必是真的目錄），三個目錄就算已經刪掉了也停得下來。

### Windows PowerShell 5.1

輸出被轉向時（例如從別的程式或遠端執行），5.1 會把原生指令寫到 stderr 的每一行變成錯誤紀錄，在 `$ErrorActionPreference = "Stop"` 之下第一行就會讓腳本中止；docker 的建置與 compose 進度、還有「No such image」都寫在 stderr。

所以 `run_windows.ps1` 的每一個原生指令（docker、icacls）都經過 `Invoke-Native`／`Get-NativeOutput`：只在那一次呼叫改用 `Continue`，stderr 照原文印出，成功與否只看結束碼；`Stop` 只留給 PowerShell 自己的 cmdlet。

### 啟動腳本測試

`server/tests/test_run_scripts.py` 用一個假的 `docker`（照真的 docker 的方式寫 stderr、照測試指定的結束碼結束）跑三支腳本：

- 缺掛載。
- 路徑規則（相對路徑、`..`、data 與 packs／config 重疊，含經由連結、junction 或 bind mount 的）。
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
python server/tests/test_run_scripts.py
```

全部離線，伺服器在測試行程裡綁 `127.0.0.1` 的隨機埠：token 的產生（兩個同時第一次啟動也只有一個）與私有檢查、每條路由的認證、健康檢查的語意、`501`、大小／型別／長度的拒收、session 的規則、並行與逾時、連線上限，以及與 stdio 逐位元組相同的回答。SDK 這邊的 `sdk/python/tests/test_import_direction.py` 另外檢查 SDK 沒有任何模組 import 伺服器或伺服器的依賴。
