# RFC-0004：玩家 API（seed-server `/play`）

- **狀態（Status）**：`Draft`
- **作者（Author）**：`@HentaiP`
- **建立日期（Date）**：`2026-12-19`
- **影響模組（Scope）**：`server/seed-server`（`/play` 路由、身分與登入、串流、選用限流）
- **相依**：RFC-0002（跨區存檔與共用旗標）、RFC-0003（多人共用世界）

---

## 1. 提案動機（Motivation）

RFC-0003 定義了多位玩家共用一個世界時的狀態分層、記憶隱私和回合併發。玩家怎麼連進來，還沒有定義。

現在的 seed-server 只有 `/mcp`（需要伺服器 token 的 JSON-RPC）和 `/health`；`/play` 與 `/assets` 先保留路由、回 `501`。封測需要一組給玩家用的 HTTP API：

- 封測是文字版，客戶端是網頁，所有玩家共用一個世界。預估同時在線 20～30 人。
- 玩家只限某個 Discord 伺服器的成員。登入用 Discord OAuth2，直接內建在 seed-server 的 `/play/v1/auth/*`（見 §2.3）。
- 伺服器在 NAT 後面。TLS 終止於 VM 上的通道，再轉給本機反向代理，對外只暴露網頁靜態檔與 `/play`。`/mcp` 不對外（見 §2.14）。
- 一個回合要等模型回應，通常數秒、偶爾更久，還要在同區排隊。API 必須讓客戶端看得到排隊進度，並能逐段收到敘事。

這份 RFC 定義 `/play` 的端點、身分與登入、授權、併發、選用限流、錯誤格式和隱私規則。引擎怎麼判定旗標、記憶怎麼召回，是 RFC-0003 的事；客服的回答行為、`/assets` 不在範圍內。

## 2. 具體設計方案（Detailed Design）

### 2.1 總則

- 所有玩家端點在 `/play/v1/` 之下。沒有版本的 `/play` 與未知路徑回 `404`。
- 請求與回應本文一律 `application/json; charset=utf-8`（串流端點除外，見 §2.7）。時間一律 RFC 3339 UTC，例如 `2026-12-19T01:23:45Z`。
- 沿用 seed-server 現有的規則：header 與 framing 檢查、`Origin` 檢查、`Content-Length` 必填、不接受 `Transfer-Encoding`、`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`。
- `/play` 的本文上限獨立設定（預設 8 KiB），不沿用 `/mcp` 的 1 MiB。
- 路徑與本文裡**沒有任何 `player_id` 參數**。玩家是誰，只由登入身分決定（見 §2.3）。
- 每個回應帶 `X-Request-Id`（伺服器隨機產生，與請求內容無關）。錯誤本文與存取紀錄都帶同一個值，方便對照。
- 不送任何 CORS 標頭。網頁客戶端與 API 同源，由反向代理提供。`OPTIONS` 與 `HEAD` 在 `/play` 回 `405`。
- **封測不設回合額度。** 限流是選用設定，預設關閉（見 §2.8）。濫用防護靠 RFC-0003 的「每位玩家同時一個回合」。

### 2.2 端點一覽

| 方法與路徑 | 用途 | 需要角色 |
| :--- | :--- | :--- |
| `GET /play/v1/auth/login` | 開始登入：轉址到 Discord 授權頁 | 不需憑證 |
| `GET /play/v1/auth/callback` | Discord 授權後的回呼：成員檢查、建立 session | 不需憑證 |
| `POST /play/v1/auth/logout` | 登出（結束 cookie session） | 玩家 |
| `GET /play/v1/session` | 目前身分、CSRF token、是否已有角色；啟用限流時另有額度 | 玩家 |
| `POST /play/v1/character` | 建立角色 | 玩家 |
| `GET /play/v1/character` | 取得自己的角色 | 玩家 |
| `GET /play/v1/me` | 自己的狀態：位置、任務標題、個人旗標 id | 玩家＋角色 |
| `POST /play/v1/turns` | 送出行動（一個回合） | 玩家＋角色 |
| `GET /play/v1/turns` | 自己的回合紀錄（新到舊，分頁） | 玩家＋角色 |
| `GET /play/v1/turns/{turn_id}` | 取得一個回合的狀態與結果 | 玩家＋角色 |
| `GET /play/v1/turns/{turn_id}/events` | 該回合的 SSE 串流 | 玩家＋角色 |
| `DELETE /play/v1/turns/{turn_id}` | 取消自己的回合 | 玩家＋角色 |
| `GET /play/v1/world` | 世界層摘要 | 玩家 |
| `GET /play/v1/announcements` | 世界公告 | 玩家 |
| `POST /play/v1/support/messages` | 對客服（MHCP001）送一則訊息 | 玩家 |
| `GET /play/v1/support/messages` | 自己與客服的對話 | 玩家 |
| `GET /play/v1/support/messages/{message_id}/events` | 該則訊息的回覆串流 | 玩家 |

除上表之外，**不提供**回合以外的世界讀取端點（例如「附近有誰」、線上名單）。這類需求留給後續 RFC（見 §6）。

### 2.3 身分、登入與授權

**身分欄位。** 登入成功後，伺服器在內部持有一個身分，API 只用到下面這些：

| 欄位 | 說明 |
| :--- | :--- |
| `player_id` | 穩定識別碼，`p_` 加隨機字串。第一次登入時產生，存在伺服器的對照表裡（對照 Discord 使用者 ID）。API 回應只給自己的 `player_id`，從不給別人的。RFC-0003 要求的「每位玩家有穩定的識別碼」就是它。 |
| `display_name` | Discord 伺服器暱稱，登入時取一次，只用來預設角色名的建議，不當作遊戲內名稱。 |
| `member` | 是否仍是指定 Discord 伺服器的成員。登入時檢查；之後每 6 小時重新檢查（`member_recheck_seconds`）。 |

伺服器不保存玩家的 Discord OAuth token、電子郵件或頭像。換到使用者 ID 之後，OAuth token 立即丟掉。

**憑證：只有網頁 cookie session。** 封測不做個人 bearer token，也沒有 `/tokens` 端點（見 §6）。

| 憑證 | 規則 |
| :--- | :--- |
| session cookie | 名稱 `__Host-seed_play`；值是 32 位元組隨機（`secrets.token_urlsafe`），**伺服器只存雜湊**；`HttpOnly`、`Secure`、`SameSite=Strict`、`Path=/`、不帶 `Domain`。閒置 24 小時、最長 7 天後失效。 |

- **`/mcp` 的伺服器 token 與玩家 session 互不通用。** 伺服器 token 打到 `/play/v1/*` 是 `401`；玩家 session cookie 打到 `/mcp` 也是 `401`。`/health` 不變，不需憑證。
- 憑證驗證順序：framing → `Origin` → 憑證 → 成員 → 路由與方法 → 本文。與現有 `/mcp` 的順序一致，`Origin` 檢查仍在所有路由、所有其他檢查之前。`/play/v1/auth/login` 與 `/play/v1/auth/callback` 不需憑證，但仍先過 framing 與 `Origin`。
- **資料範圍：玩家只能讀寫自己的玩家層。** 每個端點的資料都以 session 解出的 `player_id` 查詢。別人的回合、訊息、角色，一律回 `404`，與「不存在」的回應完全一樣，不洩漏是否存在。

**Discord 登入（內建於 seed-server）。** 不另立服務。最小流程如下，使用授權碼流程加 PKCE，scope 只要 `identify`：

1. **授權。** `GET /play/v1/auth/login`：伺服器產生隨機 `state` 與 PKCE `code_verifier`，暫存在伺服器端（5 分鐘、只能用一次），並設一個短效 cookie `__Host-seed_play_oauth`（值為 `state` 綁定用的隨機值，`HttpOnly`、`Secure`、`SameSite=Lax`、5 分鐘；用 `Lax` 是因為從 Discord 轉回來是跨站的頂層導覽，`Strict` 不會被送出）。然後回 `302` 到 Discord 授權頁，`redirect_uri` 是設定值。
2. **回呼。** `GET /play/v1/auth/callback?code=…&state=…`：
   - `state` 必須與暫存值和 `__Host-seed_play_oauth` 都相符，且未用過、未過期；否則視為失敗。使用者在 Discord 端拒絕授權也視為失敗。
   - 用 `code` 與 `code_verifier` 向 Discord 換取 token，呼叫一次「取得目前使用者」，得到 Discord 使用者 ID，然後**立即丟掉 token**。
3. **成員檢查。** 用伺服器層保存的 Discord 應用程式憑證（機器人），查詢該使用者是否在指定的 Discord 伺服器，並取得伺服器暱稱當 `display_name`。不是成員：不建立 session，失敗原因是 `not_member`。
4. **建立 session。** 以 Discord 使用者 ID 在對照表查 `player_id`，沒有就新建。產生 session 值，**只把雜湊寫入儲存**，用 `Set-Cookie` 把原值給瀏覽器，並清掉 `__Host-seed_play_oauth`。
5. **結果轉址。** 成功與失敗都回 `302` 到網頁客戶端的設定路徑（`post_login_path`）。失敗時帶 `?login_error=<code>`，`code` 只會是 `denied`、`state_invalid`、`not_member`、`unavailable`，不帶其他細節。轉址目標是靜態頁，不需要憑證。
6. **登出。** `POST /play/v1/auth/logout`（cookie 請求，適用 §2.3 的 CSRF 規則）：刪除該 session 的雜湊紀錄，回 `204`，並以 `Max-Age=0` 清掉 cookie。`csrf` 隨 session 一起失效。

Discord 應用程式的 client secret 與機器人憑證屬祕密值，不放在 `server.json`，由部署的祕密機制（環境變數或祕密檔）提供，不得出現在任何回應或日誌裡。

**成員資格。**

- 每 6 小時重新檢查一次。查到不是成員：該玩家標記為非成員，**之後的請求一律 `403 not_member`**，並使其所有 session 失效。
- **進行中的回合讓它完成**：已在 `queued` 或 `running` 的回合照常執行、提交，已開啟的該回合串流可以送完。不因此回滾。完成之後，該玩家的任何請求都被拒絕，所以他之後取不到結果；結果仍留在玩家層。
- Discord 暫時查不到時，沿用上一次的檢查結果，並在下個間隔再試；不因為查詢失敗就把玩家踢出。

**CSRF 與 Origin。**

- 帶 `Origin` 的請求，來源不在 `allowed_origins` 就是 `403`。這是現有規則，所有路由都適用。部署時 `allowed_origins` 只放網頁客戶端的來源。反向代理必須把 `Origin` 原樣轉發（見 §2.14）。
- cookie 的 `POST`／`DELETE` 另外要求：(1) 必須有 `Origin`，且在 `allowed_origins` 裡；(2) 必須帶 `X-Seed-CSRF`，值等於 `GET /play/v1/session` 回的 `csrf`（綁定該 session，登出即失效）。缺任一項是 `403 csrf_failed`。
- `GET` 不改變狀態，允許沒有 `Origin`（同源導覽不會送），有就照上面檢查。
- 有本文的請求必須是 `application/json`（否則 `415`）；這也讓跨站表單送不出去。

### 2.4 角色與狀態

**建立角色。** `POST /play/v1/character`

```json
{"name": "艾琳", "appearance": "披著灰色斗篷的旅人"}
```

- `name`：必填，NFC 正規化，去頭尾空白後 **2～24 個字元**。規則：
  - 允許：漢字、假名、拉丁字母、數字，以及名字中間的單一空格、`·`、`-`。
  - 不允許：emoji 與控制字元，以及上述以外的字元。
  - 在世界裡**不分大小寫唯一**。比對時先做 NFKC 與 casefold，所以全形與半形、大小寫寫法視為同一個名字。唯一性是 RFC-0003 §2.2 守門檢查（精確比對玩家名稱）的前提。
  - **保留字**不能用：世界包裡所有 NPC 的名稱，以及 `Cardinal`、`MHCP001`、`ユイ`、`GM`。保留字清單可由部署設定 `reserved_names` 擴充（只增不減）。保留字同樣以 NFKC 與 casefold 比對。
- `appearance`：選填，最多 200 字元，純文字。
- 成功回 `201`、`Location: /play/v1/character`，本文是角色物件。每位玩家只有一個角色；已經有了回 `409 character_exists`；名稱已被其他玩家使用回 `409 name_taken`；格式不符或是保留字回 `422 invalid_name`（`details.reason` 為 `format` 或 `reserved`，不說明保留字清單的內容）。
- 起始區域與起始位置由世界包決定，不由客戶端指定。
- **v1 不開放玩家自助改名、刪除或重置角色。** 營運端（GM）可以手動重置某位玩家的角色；這是營運操作，不經 `/play`，本 RFC 不定義其介面。

`GET /play/v1/character` 回自己的角色；沒有則 `404 no_character`。

**自己的狀態。** `GET /play/v1/me`

```json
{
  "me": {
    "player_id": "p_9f2c…",
    "character": {"name": "艾琳", "appearance": "…"},
    "location": {"zone": "zone-021", "label": "北門廣場"},
    "quests": [{"title": "…"}],
    "flags": [{"id": "met_old_musician"}],
    "state_version": 12,
    "active_turn": null
  }
}
```

- 內容只來自玩家層。v1 的任務只回 `title`（世界包任務的 frontmatter 已有），旗標只回 `id`。**玩家可見的任務與旗標說明文字不在 v1**，另開 RFC。
- `flags` 只列這位玩家的個人旗標（`scope: player`）；世界旗標在 `/world`。
- `state_version`：這位玩家的玩家層版本，每個回合提交加一。客戶端用它判斷先後，不用它做寫入條件。
- `active_turn`：進行中（`queued` 或 `running`）的回合 id，沒有則 `null`。重新整理頁面後，客戶端靠它接回串流。
- 還沒有角色回 `404 no_character`。

### 2.5 回合

**送出行動。** `POST /play/v1/turns`

```json
{"client_turn_id": "7b0d3c1e-…", "action": "我向老樂師打聽那支笛子。"}
```

- `client_turn_id`：必填，客戶端產生的 UUID，同一位玩家 24 小時內唯一。用於斷線重送：同一個 id、同樣內容再送，回 `200` 與既有的回合，不再排一次；同一個 id 但內容不同回 `409 idempotency_conflict`。
- `action`：必填，NFC 正規化，去頭尾空白後 1～500 字元，不含控制字元（換行允許，最多 5 行）。不符回 `422 invalid_action`。
- 成功回 `202`：

```json
{"turn": {"id": "t_4c1a…", "seq": 13, "status": "queued", "position": 2,
          "created_at": "2026-12-19T01:23:45Z"}}
```

  並帶 `Location: /play/v1/turns/t_4c1a…`。啟用限流時另帶 §2.8 的 `RateLimit-*` 標頭。
- 這個請求只做驗證、（啟用限流時）扣額度、排進佇列，**不等模型**，所以不受 `request_timeout_seconds` 影響，也不佔用 `/mcp` 的工作槽（見 §2.6）。

**回合狀態。**

| `status` | 意義 |
| :--- | :--- |
| `queued` | 在該區佇列裡等。`position` 是前面還有幾個回合（含正在執行的）；`0` 表示前面沒有，馬上開始。 |
| `running` | 正在執行（讀取世界層與玩家層、模型回應、**整回合驗證**、提交）。 |
| `committed` | 已驗證並提交。結果與引擎確認的狀態在回應裡。 |
| `voided` | 作廢，沒有寫入任何東西。`error` 說明原因（§2.9 的作廢代碼）。取消也是 `voided`，原因 `cancelled`。 |

`committed` 與 `voided` 是終態。

**取得回合。** `GET /play/v1/turns/{turn_id}`

```json
{"turn": {"id": "t_4c1a…", "seq": 13, "status": "committed",
          "action": "我向老樂師打聽那支笛子。",
          "narration": "老樂師放下琴弓……",
          "state": {"state_version": 13, "location": {"…": "…"}, "quests": ["…"], "flags": ["…"]},
          "created_at": "…", "finished_at": "…"}}
```

- `state` 與 `/me` 的內容同形，是這個回合**提交當下**引擎確認的狀態。`voided` 的回合沒有 `narration` 與 `state`，改有 `error`（與 §2.9 的錯誤物件同形）。
- 這個端點可查詢的回合紀錄保留最近 200 個或 7 天（取先到者）；之後 `404 turn_not_found`。行動原文在玩家層的保存期限是另一件事，見 §2.12。
- `GET /play/v1/turns?limit=20&before=<seq>`：自己的回合紀錄，新到舊，`limit` 最大 50。供客戶端重連後補齊畫面。

**取消。** `DELETE /play/v1/turns/{turn_id}`（無本文）：

- `queued`：立即移出佇列，變成 `voided`／`cancelled`。
- `running`：標記取消，引擎在提交前檢查；已經提交就不能取消，回 `409 turn_already_committed`。
- 終態：`409 turn_finished`。
- 啟用限流時的額度處理見 §2.8。

**併發規則（與 RFC-0003 §2.3 一致）。**

- **每位玩家同時最多一個進行中的回合。** 還有 `queued` 或 `running` 的回合時再送：`409 turn_in_progress`，`details.turn_id` 指向它。這是封測的主要濫用防護。
- **同區序列化，不同區並行。** 佇列以玩家目前所在區域為鍵，先進先出。
- 回合提交時若世界層版本已被別的回合改過，引擎重新驗證；不通過則作廢，`voided`／`revalidation_failed`。伺服器**不自動重跑**，由玩家重新送出。
- 每區佇列長度有上限（預設 32）。滿了：`503 zone_busy`，帶 `Retry-After`。
- 排隊逾時（預設 120 秒）：作廢，`queue_timeout`。執行逾時（預設 90 秒，含模型回應、驗證與提交）：作廢，`turn_timeout`，並釋放佇列，下一位照常進行。
- **單一程序可以接受。** 伺服器重啟時，所有進行中的回合作廢，錯誤碼 `server_restarted`，客戶端據此提示玩家重送；已提交的不受影響。佇列不跨重啟保存。
- 回合是交易：`committed` 之前，玩家層與世界層都沒有被改。`voided` 的回合不留下半個結果。

作廢原因（`voided` 的 `error.code`）：`cancelled`、`queue_timeout`、`turn_timeout`、`revalidation_failed`、`rule_violation`（旗標違規，或 RFC-0003 §2.2 的名稱守門檢查不過）、`model_unavailable`、`server_restarted`。

### 2.6 執行資源

- 回合由**獨立的執行池**處理（預設最多同時執行 4 個回合，可設定），不與 `/mcp` 共用 `max_concurrency` 的工作槽。這樣模型很慢時，`/mcp` 與 `/health` 不會被擠掉。
- 執行池滿了，回合留在佇列等；這是排隊，不是錯誤。
- 串流連線佔用連線數（`max_connections`）但不佔工作槽。每位玩家最多同時 2 條串流，超過回 `429 too_many_streams`。全伺服器串流上限（預設 32）獨立設定；滿了回 `503 server_busy`。
- 封測預估同時在線 20～30 人，每人通常一條串流。**預設連線預算（`max_connections` 64、串流上限 32）足夠**，封測不需要調高。同時在線人數預期超過約 30 人時才需重新評估。

### 2.7 串流（SSE）

`GET /play/v1/turns/{turn_id}/events`，回應 `Content-Type: text/event-stream; charset=utf-8`，帶 `Cache-Control: no-store` 與 `X-Accel-Buffering: no`（讓反向代理不要緩衝），不帶 `Content-Length`，結束後關閉連線。每 15 秒送一行 `: ping` 註解維持連線。

**驗證通過才送出。** 引擎先完成整個回合：模型回應、旗標與登場條件驗證、RFC-0003 §2.2 的名稱守門檢查、提交。**全部通過之後才開始送 `narration`**。串流只用來逐段送出已驗證的內容與狀態；不送暫定內容，也不需要收回。

事件：

| `event` | `data`（JSON） | 說明 |
| :--- | :--- | :--- |
| `queued` | `{"position": 2}` | 進佇列，以及位置改變時再送。位置只是前面的回合數，不含任何其他玩家的資訊。 |
| `started` | `{}` | 開始執行。 |
| `narration` | `{"segment": 0, "text": "…"}` | 一段已驗證的敘事。`segment` 從 0 遞增。只會出現在回合提交之後。 |
| `committed` | `{"narration": "…全文…", "state": {…}}` | 終態。`narration` 是全文，必定等於所有 `narration` 段落依序相接；`state` 同 §2.5。 |
| `voided` | `{"error": {…}}` | 終態。`error` 是 §2.9 的錯誤物件。因為驗證在送出之前，`voided` 之前不會有任何 `narration`。 |

- 每個事件有 `id:`（該回合內遞增的整數）。斷線後以 `Last-Event-ID` 重連，伺服器補送之後的事件；回合已結束時，重送到終態事件為止，之後關閉。事件保留到回合紀錄過期。
- 名稱守門維持 RFC-0003 §2.2 的**整回合檢查**：整回合敘事提到其他玩家的名稱而該事件對本玩家不可見，整個回合作廢（`rule_violation`），一個段落都不送。因為先驗證再串流，不需要逐段檢查。
- 非終態的回合開串流：先送目前的 `queued` 或 `started`，再接上之後的事件。回合已終態：只重送事件到終態。
- 回合在送出 `narration` 時已經提交，所以客戶端在串流中途斷線，不會有狀態不一致的問題，用 `GET /play/v1/turns/{turn_id}` 就能取回全文與狀態。
- 客戶端也可以不用串流，輪詢 `GET /play/v1/turns/{turn_id}`（建議間隔不短於 2 秒）；兩種方式得到的終態相同。
- 串流最長存活時間是排隊逾時加執行逾時再加一小段餘裕；超過就由伺服器關閉，客戶端用 `GET` 取回終態。

### 2.8 限流（選用，預設關閉）

**封測不設回合額度。** 本節是選用規格：設定 `rate_limits.enabled=true` 才生效；預設 `false`，此時下列限制、`RateLimit-*` 標頭、額度退還與 `429` 的額度類錯誤碼都不會出現。不論是否啟用，防止同一位玩家同時多個回合的 `409 turn_in_progress`、每位玩家串流數與全伺服器串流數的上限都照常生效。

啟用時的預設參數，皆可由伺服器設定：

| 範圍 | 限制 | 超過時 |
| :--- | :--- | :--- |
| 每位玩家，送出回合 | 每 60 秒滑動視窗 6 次 | `429 rate_limited_minute` |
| 每位玩家，送出回合 | 每日 200 次（每日在設定的時區 00:00 重置，預設 UTC） | `429 rate_limited_daily` |
| 每位玩家，讀取（所有 `GET`） | 每分鐘 120 次 | `429 rate_limited` |
| 每位玩家，客服訊息 | 每分鐘 6 次、每日 100 次，與回合額度分開計算 | `429 rate_limited_minute`／`rate_limited_daily` |
| 每位玩家，建立角色 | 每小時 5 次 | `429 rate_limited` |
| 每個用戶端位址，憑證驗證失敗 | 每分鐘 20 次 | `429 rate_limited_auth` |

- **只有被接受的請求才扣額度。** 被拒絕的請求（4xx、429、`turn_in_progress`、`client_turn_id` 重送）不扣。
- **額度退還。** 回合作廢的原因不在玩家時，退還該回合在每分鐘與每日額度的各一次：`queue_timeout`、`turn_timeout`、`revalidation_failed`、`rule_violation`、`model_unavailable`、`server_restarted`，以及 `queued` 時的 `cancelled`。`running` 時取消成功的回合不退還。
- 每日額度的計數保存在 `<data>` 底下，重啟不重置。每分鐘的視窗只在記憶體，重啟後歸零。
- 超過時一律帶 `Retry-After`（整數秒，無條件進位）。每日額度的 `Retry-After` 是距離下次重置的秒數。錯誤本文的 `retry_after` 同值。
- 啟用時，回合與客服端點的所有回應另帶 `RateLimit-Limit`、`RateLimit-Remaining`、`RateLimit-Reset`（每分鐘視窗；`RateLimit-Reset` 為秒數），讓客戶端提前顯示剩餘次數。`GET /play/v1/session` 的 `limits` 欄位給出每日額度的剩餘；未啟用時 `limits` 為 `null`。
- **客服不受回合額度影響。** 客服訊息與回合分開計算；預設（未啟用限流）客服也不限。
- 用戶端位址的取法見 §2.14。

### 2.9 錯誤格式

`/play` 路由內的所有錯誤都是這個 JSON 物件，`Content-Type: application/json`：

```json
{"error": {"code": "invalid_action", "message": "行動內容不能是空的。",
           "request_id": "r_5a8e…", "retry_after": 12, "details": {}}}
```

- `code`：穩定的英文代碼，客戶端依它判斷。`message`：給人看的一句話，不保證穩定，不含任何其他玩家的資訊。`retry_after` 與 `details` 只在有意義時出現。
- 還沒走到路由就被拒絕的請求（framing、header 區塊、`Origin` 不在清單、`Content-Length` 等，現有 seed-server 在路由之前的檢查），維持現有的 `text/plain` 單行回應，不改成 JSON。客戶端遇到非 JSON 的錯誤回應，應當作一般的連線錯誤處理。反向代理自己產生的錯誤同樣可能不是 JSON。
- `/play/v1/auth/login` 與 `/play/v1/auth/callback` 是瀏覽器導覽，失敗時用 `302` 加 `login_error`（見 §2.3），不回 JSON。

| HTTP | `code` | 情況 |
| :--- | :--- | :--- |
| 400 | `bad_request` | 本文不是合法 JSON，或欄位缺漏、型別不對。 |
| 401 | `unauthenticated` | 沒有 session，或 session 無效、過期、已登出。`details.login` 是登入入口路徑（`/play/v1/auth/login`）。 |
| 403 | `not_member` | 不是指定 Discord 伺服器的成員。 |
| 403 | `csrf_failed` | cookie 請求缺 `Origin`、缺或錯的 `X-Seed-CSRF`。 |
| 404 | `not_found` | 路徑不存在。 |
| 404 | `no_character` | 還沒有角色（`GET`）。 |
| 404 | `turn_not_found` | 回合或訊息不存在、已過期，**或屬於別人**。 |
| 405 | `method_not_allowed` | 方法不對，帶 `Allow`。 |
| 406 | `not_acceptable` | `Accept` 不接受 JSON（串流端點不接受 `text/event-stream` 時同）。 |
| 409 | `no_character` | 還沒有角色就送回合（`POST`）。 |
| 409 | `character_exists` | 已經有角色。 |
| 409 | `name_taken` | 角色名稱已被其他玩家使用。 |
| 409 | `turn_in_progress` | 已有進行中的回合。`details.turn_id`。 |
| 409 | `idempotency_conflict` | 同一個 `client_turn_id`，內容不同。 |
| 409 | `turn_already_committed` | 取消時回合已提交。 |
| 409 | `turn_finished` | 回合已是終態，不能取消。 |
| 411 | `length_required` | 有本文但沒有 `Content-Length`（路由內才判斷的情況）。 |
| 413 | `payload_too_large` | 本文超過 `/play` 的上限。 |
| 415 | `unsupported_media_type` | 本文不是 `application/json`。 |
| 422 | `invalid_name` | 角色名稱不合規則，或是保留字（`details.reason`）。 |
| 422 | `invalid_action` | 行動文字為空、太長或含控制字元。 |
| 422 | `invalid_message` | 客服訊息為空或太長。 |
| 429 | `rate_limited_minute` | 啟用限流時：每分鐘額度用完。 |
| 429 | `rate_limited_daily` | 啟用限流時：每日額度用完。 |
| 429 | `rate_limited` | 啟用限流時：讀取、建立角色超額。 |
| 429 | `rate_limited_auth` | 啟用限流時：同一位址憑證驗證失敗太多次。 |
| 429 | `too_many_streams` | 這位玩家的串流連線已達上限（不論是否啟用限流）。 |
| 500 | `internal` | 伺服器內部錯誤；本文不說明原因，只有 `request_id`。 |
| 503 | `zone_busy` | 該區佇列已滿。帶 `Retry-After`。 |
| 503 | `server_busy` | 工作槽、連線或串流用完。帶 `Retry-After`。 |
| 503 | `world_paused` | 世界暫停（維護中）。帶 `Retry-After`（可估才帶）。 |
| 503 | `support_unavailable` | 客服服務沒有設定或沒有回應。 |

作廢原因（§2.5）只出現在回合的 `error` 裡，不是 HTTP 錯誤：`GET` 一個作廢回合是 `200`，`status` 為 `voided`。它們使用同一個錯誤物件格式。

### 2.10 世界公告與世界層摘要

**`GET /play/v1/world`**：世界層摘要，所有玩家看到的內容一樣。

```json
{"world": {"world_id": "world-001", "version": 481,
           "clock": {"day": 12, "period": "dusk"}, "weather": "drizzle",
           "highlights": [{"id": "a_91", "at": "…", "text": "…"}]}}
```

- 只含 `audience: world` 的內容：世界時鐘與週期、天氣、最近的公開世界事件（最多 10 筆，由引擎產生玩家可讀的短句）。
- **不含** NPC 的位置與作息、尚未揭露的世界旗標，也不含線上玩家名單或人數。這些要靠遊玩發現，或另開 RFC。
- 世界暫停時仍可讀取。
- 除 `/world` 與 `/announcements` 之外，**不提供**其他回合以外的世界讀取端點（例如「附近有誰」）。

**`GET /play/v1/announcements?after=<cursor>&limit=20`**：世界公告，由舊到新。

```json
{"items": [{"id": "a_92", "at": "…", "kind": "world_event", "text": "…"},
           {"id": "a_93", "at": "…", "kind": "notice", "text": "今晚 22:00 維護。"}],
 "next": "c_93"}
```

- `kind`：`world_event`（`audience: world` 的世界事件）或 `notice`（營運公告）。
- `after` 是不透明的游標；省略時回最近的 `limit` 筆。`next` 是下一次呼叫要帶的游標。`limit` 最大 50。
- 客戶端自己保存游標。這個端點不會移動引擎內「玩家可見的世界事件游標」（RFC-0003 §2.1），那個游標只由回合提交推進。
- **公開世界事件預設不寫出觸發的玩家。** 事件文字不含觸發者的名稱，即使該事件本身是公開的。需要記錄誰做了什麼的事件（例如「首殺」紀錄）不在本 RFC，交給相關 RFC 處理。

### 2.11 客服入口（MHCP001）

這一節只定義路由與身分，不定義客服怎麼回答。

- 客服**走 `/play`**，沒有另外的管道。`POST /play/v1/support/messages`，本文 `{"client_message_id": "<uuid>", "text": "…"}`，`text` 1～1000 字元。回 `202`，`{"message": {"id": "m_…", "status": "pending"}}`。同一個 `client_message_id` 重送的規則同 §2.5。
- `GET /play/v1/support/messages?after=<cursor>&limit=20`：自己與客服的對話，由舊到新。
- `GET /play/v1/support/messages/{message_id}/events`：該則訊息的回覆串流，格式與 §2.7 相同；事件名稱 `reply`（`{"segment": n, "text": "…"}`）、`done`、`failed`（帶錯誤物件）。
- 伺服器轉給 MHCP001 的身分只有：`player_id`、`display_name`、角色名稱（若有）、客戶端回報的語系。
- **資料範圍：客服只能讀該玩家自己可見的資料，加上世界公開資料**（RFC-0003 的 `audience: world` 與 `audience: player:<該玩家>`）。它讀不到別的玩家的玩家層，也讀不到未公開的世界層內容。需要更多權限時另開 RFC。
- **對話保留 30 天**，到期刪除。
- 客服對話與遊戲回合分開存放、分開計算：不進回合佇列、不影響世界層與玩家層、不寫進 NPC 記憶，**不受回合額度影響**。預設（未啟用限流）客服也不限；啟用限流時才適用 §2.8 的客服額度，與回合額度各算各的。
- 客服服務沒有設定時回 `503 support_unavailable`；路由與身分規則仍然生效。

### 2.12 隱私

- **回應只含這位玩家可見的內容**，也就是 RFC-0003 的 `audience: world` 與 `audience: player:<自己>`。沒有任何端點可以指定別人的 `player_id`。別人的資源回 `404`，與不存在無法區分。
- 排隊位置是前面的回合數，不含身分。`409 turn_in_progress` 的 `details` 只有自己的回合 id。
- 錯誤訊息、日誌與限流標頭不含別的玩家的任何資訊。
- **伺服器紀錄：**
  - 存取紀錄維持現有格式：用戶端位址、方法、路由名稱、狀態碼，再加 `X-Request-Id`。**不記**請求目標、查詢字串、cookie、`Authorization`、`X-Seed-CSRF`、行動原文、敘事、客服訊息。路由名稱仍是 `/play`。
  - 例外狀況（內部錯誤、逾時）的紀錄只寫例外型別與 `request_id`，不引用請求內容，與現有的 `500` 處理一致。
- **行動原文保存 30 天。** 回合紀錄（玩家層的一部分，RFC-0003 的對話歷史）保存行動原文與回合結果，到期刪除。**玩家可以要求刪除**自己的行動原文：向營運提出，由營運端刪除，v1 沒有自助刪除的端點。刪除不影響已提交的狀態。
- 除此之外不保存玩家的私人資料：不存 Discord OAuth token、電子郵件、頭像；Discord 使用者 ID 只存在 `player_id` 的對照表裡。
- 憑證只存雜湊。session 的原值只在建立時給瀏覽器一次。

### 2.13 設定

新增一組 `play` 設定（`server.json` 內的一個物件），預設**不啟用**：

| 鍵 | 預設 | 說明 |
| :--- | :--- | :--- |
| `enabled` | `false` | 啟用 `/play`。 |
| `max_body_bytes` | `8192` | `/play` 的本文上限。 |
| `max_running_turns` | `4` | 同時執行的回合數。 |
| `zone_queue_max` | `32` | 每區佇列長度。 |
| `queue_timeout_seconds` | `120` | 排隊逾時。 |
| `turn_timeout_seconds` | `90` | 執行逾時。 |
| `max_streams`、`max_streams_per_player` | `32`、`2` | 串流上限。 |
| `session_idle_seconds`、`session_max_seconds` | `86400`、`604800` | 玩家 session。 |
| `member_recheck_seconds` | `21600` | 重新檢查 Discord 成員資格（6 小時）。 |
| `action_retention_days` | `30` | 行動原文與回合紀錄的保存天數。 |
| `support_retention_days` | `30` | 客服對話的保存天數。 |
| `reserved_names` | `[]` | 額外的保留角色名；與內建清單（NPC 名、`Cardinal`、`MHCP001`、`ユイ`、`GM`）合併。 |
| `trusted_proxies` | `[]` | 可信的反向代理位址。封測部署設為 `["127.0.0.1"]`。 |
| `rate_limits.enabled` | `false` | 啟用 §2.8 的限流。 |
| `rate_limits.turns_per_minute`、`rate_limits.turns_per_day` | `6`、`200` | 啟用時的回合限額。 |
| `rate_limits.daily_reset_timezone` | `"UTC"` | 啟用時每日額度的重置時區。 |
| `auth.discord_client_id`、`auth.discord_guild_id` | 無 | Discord 應用程式 ID 與指定的伺服器 ID。 |
| `auth.redirect_uri`、`auth.post_login_path` | 無 | OAuth 回呼位址，以及登入後轉址的網頁路徑。 |

Discord 的 client secret 與機器人憑證不屬於這個物件（見 §2.3），也不得出現在這份設定的回應或日誌裡。

### 2.14 反向代理與部署

- **拓撲。** 對外的 TLS 終止於 VM 上的通道端點；通道把請求轉給本機的反向代理；反向代理再轉給 seed-server。seed-server 只收來自本機反向代理的連線。`/mcp` 不經反向代理對外。
- **`trusted_proxies` 只信任 `127.0.0.1`。** 用戶端位址只從 `trusted_proxies` 送來的 `X-Forwarded-For` 取（取最右邊一個不屬於 `trusted_proxies` 的位址）；其他來源的 `X-Forwarded-For` 一律忽略。
- **`Origin` 必須原樣轉發。** 反向代理不得移除、改寫或補上 `Origin`；§2.3 的 CSRF 與來源檢查依賴它。
- 反向代理對 SSE 端點要關閉緩衝（`X-Accel-Buffering: no` 已帶），讀取逾時要大於串流的最長存活時間。
- 因為 TLS 在代理之前終止，`Secure` cookie 對瀏覽器仍然成立；代理要確保對外只有 HTTPS。

## 3. 相容性與遷移影響（Compatibility & Migration）

- **`/mcp`**：路由、伺服器 token、session、回應完全不變。玩家 session 不能用在 `/mcp`，伺服器 token 也不能用在 `/play/v1/*`（啟用時）。
- **`/health`**：不變，不需憑證，不受玩家限流影響。
- **`/assets`**：維持 `501`。
- **未啟用 `/play`（預設，包含單人本機模式）**：行為與現在完全一樣，`/play` 與其下路徑需要伺服器 token，回 `501`。單人遊玩不需要這組 API，也不需要 Discord 設定。
- **啟用後**：`/play/v1/*` 改用玩家 session，不再要求伺服器 token；`/play` 其他路徑回 `404`。
- **現有檢查**：framing、`Origin`、`Content-Length`、header 區塊上限都照舊；`Origin` 檢查仍在所有路由、所有其他檢查之前。
- **新增設定**：`server.json` 的 `play` 物件是新的已知鍵；沒有它時等於未啟用。其他鍵不變。限流預設關閉，所以啟用 `/play` 不會同時啟用任何額度。
- **存檔**：玩家層與世界層沿用 RFC-0003 的 `the-seed/player-save/v1`、`the-seed/world-save/v1`。本 RFC 只要求另存「玩家 ID 對照表」「session 的雜湊」，啟用限流時再加「每日額度計數」，這些放在 `<data>` 之下，不進世界包也不進存檔。
- **版本**：路徑帶 `v1`。之後的不相容改動走 `/play/v2/`；v1 的欄位只增不改。

## 4. 替代方案與風險評估（Alternatives & Risks）

| 做法 | 不採用的原因 |
| :--- | :--- |
| 封測就提供個人 bearer token | 封測客戶端只有網頁，用不到；多一組憑證與端點就多一塊攻擊面。移到未來工作（§6）。 |
| 只用 bearer token，不用 cookie | 網頁客戶端要自己存 token，放在 `localStorage` 會被頁面上的腳本讀走；`HttpOnly` cookie 較安全。 |
| 玩家直接用 `/mcp` 的伺服器 token | 那是營運用的全權憑證，不能發給玩家；也沒有玩家之間的隔離。 |
| 另立獨立的登入服務處理 Discord OAuth | 多一個要部署與保護的服務，session 還要在兩個服務之間共享。內建在 `/play/v1/auth/*`，session 只存雜湊，一處就夠。 |
| WebSocket | 雙向、可以推更多東西，但需要自己處理升級握手、`Origin`、心跳與 framing，與現有 HTTP 伺服器的嚴格檢查不好配合。這裡只有伺服器往客戶端單向推，SSE 就夠，也能直接穿過反向代理。 |
| 回合同步回應（一個請求等到結果） | 模型回應加排隊可能超過代理與瀏覽器的逾時；也無法顯示排隊位置。 |
| 邊產生邊送暫定段落，最後才驗證 | 回合可能在最後才作廢，已顯示的段落要收回，不可見的名稱也可能先到玩家眼前。改為整回合驗證通過才開始送（§2.7）。 |
| 封測就設每分鐘與每日回合額度 | 封測人數少（20～30 人），「每位玩家同時一個回合」已能擋住濫用；額度先做成選用設定，需要時再開。 |
| 以 `player_id` 放在路徑 | 容易寫出少一個檢查就能讀到別人資料的端點。不放，身分只來自 session。 |
| 限流只做全域 | 一位玩家就能占滿，影響其他人。（啟用限流時採每位玩家計算。） |

風險：

- **首字延遲**：因為整回合驗證通過才開始送，玩家要等完整的模型回應與驗證才看到第一個字；串流只是逐段送出已驗證的內容，不縮短等待。客戶端要顯示「排隊中」「處理中」的狀態。封測先量測等待時間。
- **單一程序**：佇列、串流都在記憶體，只支援單一 seed-server 程序（啟用限流時，視窗也在記憶體）。封測可以接受；重啟會作廢進行中的回合，回報 `server_restarted`，玩家重送即可。要多程序時需另外設計共享狀態。
- **連線數**：串流占用連線。預估同時在線 20～30 人，預設 `max_connections`（64）與串流上限（32）足夠。人數成長超過約 30 人時要重新評估，並一併檢查 `pids_limit`（見 `server/README.md`）。反向代理的讀取逾時要大於串流的最長存活時間。
- **佇列公平性**：先進先出，一位玩家不會佔兩個位置（同時一個回合），但熱門區域人多時排隊仍會長。RFC-0003 已列為風險。
- **未設額度**：封測不設回合額度，單一玩家仍可在回合間隔連續送出，消耗模型資源。濫用防護只靠同時一個回合與佇列／逾時上限；若封測發現有人濫用，可以直接啟用 §2.8 的限流，不必改程式。
- **成員資格的延遲**：被移出 Discord 伺服器的玩家，最多在 6 小時內仍可用舊 session；被偵測到後進行中的回合會完成，之後的請求一律拒絕。營運可以直接撤銷某位玩家的所有 session。
- **守門檢查的誤判**：與 RFC-0003 相同，名稱精確比對。誤殺的回合記錄 `rule_violation`（啟用限流時退還額度）。
- **OAuth 回呼的攻擊面**：`state` 單次使用並綁定瀏覽器 cookie，加上 PKCE；OAuth token 換完使用者 ID 就丟，不保存。
- **客服入口擴大攻擊面**：客服的資料範圍限制在玩家自己可見的內容與世界公開資料（§2.11）；客服能做什麼不在這裡定義。

## 5. 驗收標準（Acceptance Criteria）

以兩位玩家 A、B、兩區範例世界包、一個可控制回應時間的假模型驗證。標示「啟用限流時」的案例只在 `rate_limits.enabled=true` 時執行：

| 測試 | 預期結果 |
| :--- | :--- |
| 啟用 `/play`，A 完成 Discord 登入流程後 `GET /play/v1/session` | `200`，有 `csrf`；cookie 帶 `HttpOnly`、`Secure`、`SameSite=Strict`、`__Host-` 前綴；儲存裡只有 session 的雜湊 |
| `GET /play/v1/auth/login` | `302` 到 Discord 授權頁，帶 `state` 與 PKCE challenge；設定短效的 `__Host-seed_play_oauth` cookie |
| 回呼的 `state` 錯誤、過期、重複使用，或缺少 `__Host-seed_play_oauth` | `302` 回網頁客戶端，`login_error=state_invalid`，不建立 session |
| 使用者在 Discord 端拒絕授權 | `302` 回網頁客戶端，`login_error=denied`，不建立 session |
| 未帶憑證呼叫任一玩家端點 | `401 unauthenticated`，`details.login` 是登入入口 |
| 帶 `/mcp` 的伺服器 token 呼叫 `/play/v1/me` | `401` |
| 帶玩家 session cookie 呼叫 `/mcp` | `401` |
| 不是成員的 Discord 帳號登入 | `302` 回網頁客戶端，`login_error=not_member`，不建立 session |
| 已登入的玩家被移出 Discord 伺服器，重新檢查之後 | 進行中的回合完成並提交；之後任何請求 `403 not_member`，所有 session 失效 |
| cookie `POST` 沒有 `Origin`／缺 `X-Seed-CSRF`／`Origin` 不在清單 | 前兩者 `403 csrf_failed`（JSON）；`Origin` 不在清單是現有的 `403` 單行文字，在憑證檢查之前；都不排入回合 |
| 任一路由帶不允許的 `Origin` | `403`，在憑證檢查之前 |
| 反向代理轉發後 `Origin` 的值 | 與瀏覽器送出的原值相同 |
| `X-Forwarded-For` 來自 `127.0.0.1` 以外的位址 | 忽略；來自 `127.0.0.1` 時取最右邊一個不屬於 `trusted_proxies` 的位址 |
| A、B 各建立角色，B 取同名（含大小寫不同、全形與半形不同） | `409 name_taken`；A 再建立一次 `409 character_exists` |
| 角色名稱為 1 個字元、25 個字元、含 emoji 或控制字元 | `422 invalid_name`，`details.reason` 為 `format` |
| 角色名稱為任一 NPC 名、`Cardinal`、`MHCP001`、`ユイ`、`GM`（含大小寫變化），或 `reserved_names` 內的名字 | `422 invalid_name`，`details.reason` 為 `reserved` |
| 角色名稱為合規的中文、日文假名、拉丁字母、數字混合，長度 2 與 24 | `201` |
| 玩家嘗試改名、刪除、重置角色 | 沒有對應端點，`404`／`405`；營運端手動重置後，該玩家可重新建立角色 |
| `GET /play/v1/me` | `quests` 只有 `title`，`flags` 只有 `id`，沒有說明文字 |
| A 以 B 的 `turn_id` 呼叫 `GET`、`/events`、`DELETE` | 都是 `404 turn_not_found`，與不存在的 id 回應相同 |
| A 與 NPC 私下說了一個祕密，B 讀 `/me`、`/world`、`/announcements`、自己的回合 | 沒有任何一處出現 A 的行動或對話 |
| 公開世界事件出現在 `/world` 與 `/announcements` | 文字不含觸發的玩家名稱 |
| 呼叫「附近有誰」或其他回合以外的世界讀取路徑 | `404 not_found` |
| A 送回合（未啟用限流） | `202`，有 `Location`，沒有 `RateLimit-*` |
| A 送回合（啟用限流時） | `202`，有 `Location` 與 `RateLimit-*` |
| A 的回合未結束再送一個 | `409 turn_in_progress`，`details.turn_id` 為第一個 |
| 同一個 `client_turn_id` 重送，內容相同／不同 | `200` 同一個回合、不再排一次／`409 idempotency_conflict` |
| A、B 同區同時送出 | 依序執行；B 先收到 `queued` 且 `position` 為 `1`，A 完成後 B 收到 `started` |
| A、B 在不同區同時送出 | 兩區並行，B 的 `position` 為 `0`，互不等待 |
| 串流事件順序 | `queued`→`started`→`narration`（`segment` 遞增）→`committed`；全部 `narration` 相接等於 `committed.narration`；第一個 `narration` 出現時，`GET /turns/{id}` 已是 `committed` |
| 假模型輸出的整回合驗證失敗 | 串流沒有任何 `narration` 事件，直接 `voided` |
| 串流中途斷線，帶 `Last-Event-ID` 重連 | 補送斷線後的事件，不重複、不漏 |
| 輪詢 `GET /turns/{id}` 與串流的終態 | 內容相同 |
| 提交後 `GET /me` | `state` 等於 `committed.state`，`state_version` 加一 |
| 未啟用限流，1 分鐘內連續送出多個回合（每次等前一個結束） | 全部接受，沒有 `429`；`GET /play/v1/session` 的 `limits` 為 `null` |
| 啟用限流時：1 分鐘內送第 7 個回合 | `429 rate_limited_minute`，`Retry-After` 為視窗剩餘秒數；之後視窗過去即可再送 |
| 啟用限流時：當日第 201 個回合 | `429 rate_limited_daily`，`Retry-After` 為距下次重置的秒數；重啟伺服器後仍然受限 |
| 啟用限流時：被拒絕的請求（422、409、429） | 不扣額度 |
| 啟用限流時：作廢的回合（逾時、重新驗證失敗、`rule_violation`、`server_restarted`、`queued` 時取消） | 退還額度；`running` 時取消成功不退還 |
| 假模型逾時 | 回合 `voided`／`turn_timeout`，佇列釋放，下一位玩家照常進行 |
| 排隊超過 `queue_timeout_seconds` | `voided`／`queue_timeout` |
| 回合進行中 B 讓 A 依賴的世界旗標失效 | A 的回合 `voided`／`revalidation_failed`，A 的狀態不變 |
| 假模型輸出提到 B 的名稱而 A 看不到該事件 | 整回合驗證不過，A 的回合 `voided`／`rule_violation`，串流沒有送出任何含該名稱的內容 |
| 取消 `queued` 的回合 | `voided`／`cancelled`；取消已提交的回合 `409 turn_already_committed` |
| 同區佇列已滿再送 | `503 zone_busy`，帶 `Retry-After` |
| 伺服器重啟時有進行中的回合 | 該回合 `voided`／`server_restarted`，已提交的回合不變 |
| 同一位玩家開第 3 條串流 | `429 too_many_streams`（不論是否啟用限流） |
| 25 位模擬玩家各開一條串流，同時在線 | 全部正常，不觸發 `server_busy`；`/health` 仍在時限內回應 |
| 本文超過 8 KiB／`Content-Type` 不是 JSON／`action` 為空或含控制字元 | `413`／`415`／`422 invalid_action` |
| `/play` 的錯誤 | 全部是 §2.9 的 JSON 物件，`request_id` 與存取紀錄那一行相同 |
| header 區塊有問題或 `Transfer-Encoding` | 維持現有的 `text/plain` 單行 `400`／`411`／`431` |
| 客服訊息 | 走 `/play/v1/support/messages`；轉給 MHCP001 的身分只有 §2.11 列出的欄位；客服讀不到別的玩家的玩家層與未公開的世界層；不進回合佇列；未設定客服時 `503 support_unavailable` |
| 玩家回合送出後立刻送客服訊息，以及連續送客服訊息 | 不受回合額度影響；預設不限；啟用限流時客服額度與回合額度各算各的 |
| 客服對話與行動原文超過 30 天 | 已刪除；玩家要求刪除行動原文後，營運端刪除，已提交的狀態不變 |
| 登出（`POST /play/v1/auth/logout`） | `204`；cookie 與 `csrf` 立即失效，之後 `401` |
| 存取紀錄與例外紀錄 | 不含行動原文、敘事、cookie、查詢字串、客服訊息 |
| 啟用 `/play` 前後 `/mcp`、`/health` | 回應與現有測試完全相同；回合很慢時 `/health` 仍在時限內回應 |
| 未啟用 `/play` | `/play/v1/*` 需伺服器 token，回 `501`，與現在相同 |

- [ ] 已附上可驗證的測試案例或範例檔（實作時補兩人兩區測試，並用假模型控制逾時與輸出）
- [ ] 已於社群公開討論滿 72 小時並凝聚共識

## 6. 開放問題與未來工作

**真正未決的問題：** 沒有阻擋本 RFC 實作的未決問題。

**明確延後的項目**（本 RFC 不做，也不留待決定）：

- **個人 bearer token** 與 `/tokens`：封測不做。若之後出現文字客戶端或腳本，另開 RFC。
- **玩家自助改名、刪除、重置角色**：v1 不開放；封測由營運端手動重置。
- **玩家可見的任務與旗標說明文字**：`/me` 只回任務 `title` 與旗標 `id`；說明文字與階段另開 RFC。
- **「首殺」等需要寫出觸發玩家的紀錄**：交給相關 RFC。本 RFC 的公開世界事件預設不寫出觸發者。
- **回合以外的世界讀取端點**（例如「附近有誰」、線上名單）：留給後續 RFC。
- **多程序部署**：封測接受單一程序；需要時另行設計共享狀態。
