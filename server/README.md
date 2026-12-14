# The Seed server（`seed-server`）

一個骨架：把 `theseed.mcp` 的工具以 **MCP over HTTP**（Streamable HTTP，回應一律是 `application/json`）提供給一個受信任的世界包根目錄。遊玩 API（`/play`）與素材（`/assets`）先保留路由、回 `501`，介面留給 RFC。SDK 不依賴這裡的任何東西；伺服器依賴 SDK（`theseed-core`、`theseed-fs`、`theseed-pack`、`theseed-mcp`），本身沒有第三方依賴。

```
server/
├── seed-server/          套件 theseed_server（指令 seed-server，或 python -m theseed_server）
│   ├── src/theseed_server/   app.py（路由、認證、限制）、settings.py、token.py
│   └── tests/test_server.py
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
- `--config FILE`：JSON 設定檔，鍵只能是 `host`、`port`、`max_body_bytes`、`max_concurrency`、`max_connections`、`request_timeout_seconds`、`read_timeout_seconds`、`max_sessions`、`session_idle_seconds`、`health_cache_seconds`、`allowed_origins`；其他鍵一律拒收。命令列選項優先於設定檔。
- `SIGTERM`、`SIGINT`、`SIGHUP`（Windows 是 Ctrl+Break）：不再接新請求，正在跑的跑完，結束碼 128 + 訊號編號。啟動失敗（根目錄不能用、token 檔壞了、設定不對）是 stderr 一行、結束碼 2。

## 路由

| 路由 | 認證 | 行為 |
| :--- | :--- | :--- |
| `POST /mcp` | 要 | JSON-RPC。`initialize` 成功時回 `Mcp-Session-Id`；其餘請求都要帶它（沒帶 400、不認得或已結束 404），帶了 `MCP-Protocol-Version` 就必須是這個 session 協商出來的版本（否則 400）。只有通知或回應時是 `202`。 |
| `DELETE /mcp` | 要 | 結束 `Mcp-Session-Id` 指名的 session。 |
| `GET /mcp` | 要 | `405`：本伺服器不開事件串流。 |
| `GET /health` | 不要 | 世界包根目錄以 strict 稽核通過才是 `200 ok`，否則 `503 fail`（沒有區域也算失敗）；本文就這兩個字，不透露其他任何東西。結果最多每 `health_cache_seconds` 秒算一次，同時只算一次。 |
| `/play`、`/assets` | 要 | `501`，一行說明：這兩組 API 還是開放中的 RFC。 |

## 認證與限制

- **token**：第一次啟動時產生（`secrets.token_urlsafe(32)`），寫進 `<data>/secrets/token`，之後每次啟動沿用。檔案裡只有 token 本身（沒有換行），所以檔案的 SHA-256 就是它的指紋；日誌與啟動腳本只顯示指紋的前 8 個十六進位字，從不顯示 token。請求以 `Authorization: Bearer <token>` 帶上，比對用固定時間的 `hmac.compare_digest`。換 token：刪掉檔案再重啟。
- **Origin**：帶 `Origin` 標頭的請求（瀏覽器發出的）除非該來源在 `allowed_origins` 裡，一律 `403`，防 DNS rebinding。
- **大小**：先看 `Content-Length`：沒有就 `411`，超過 `max_body_bytes`（預設 1 MiB，與 stdio 一行的上限相同）就 `413`，本文一個位元組都不讀。`Content-Type` 必須是 `application/json`（否則 `415`），`Accept` 必須允許 `application/json`（否則 `406`）。
- **並行**：同時處理的請求最多 `max_concurrency`（預設 4），再多就 `503` 加 `Retry-After`。同一個 session 的請求一次只處理一個。
- **逾時**：處理超過 `request_timeout_seconds`（預設 30 秒）的請求回 `504` 加一則帶原 `id` 的 JSON-RPC 錯誤；那份工作會跑到結束（Python 的執行緒停不下來，工具本身各有預算），在那之前一直佔著它的並行名額。用戶端送完請求的時間上限是 `read_timeout_seconds`（預設 15 秒）。
- **連線與 session**：同時最多 `max_connections` 條連線（多的直接關閉）與 `max_sessions` 個 session（閒置超過 `session_idle_seconds` 的會被結束）。

## 測試

```bash
python server/seed-server/tests/test_server.py
```

全部離線，伺服器在測試行程裡綁 `127.0.0.1` 的隨機埠：token 的產生與權限、每條路由的認證、健康檢查的語意、`501`、大小／型別／長度的拒收、session 的規則、並行與逾時、連線上限，以及與 stdio 逐位元組相同的回答。SDK 這邊的 `sdk/python/tests/test_import_direction.py` 另外檢查 SDK 沒有任何模組 import 伺服器或伺服器的依賴。
