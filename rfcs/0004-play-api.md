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
- 沿用 seed-server 現有的規則：header 與 framing 檢查、`Origin` 檢查（在 framing 之後、其他所有檢查之前；登入兩個路徑的 `Origin: null` 例外見 §2.3）、有本文的請求 `Content-Length` 必填、不接受 `Transfer-Encoding`、`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`。
- 客戶端把伺服器給的文字（敘事、建議行動、客服回覆、公告、錯誤訊息、角色名稱）一律當純文字顯示，不解譯 HTML 或 Markdown。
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
| `GET /play/v1/session` | 目前身分、CSRF token、是否已有角色、客服顯示名；啟用限流時另有額度 | 玩家 |
| `POST /play/v1/character` | 建立角色 | 玩家 |
| `GET /play/v1/character` | 取得自己的角色 | 玩家 |
| `GET /play/v1/me` | 自己的狀態：位置、任務、個人旗標、開場、可前往的區域 | 玩家＋角色 |
| `POST /play/v1/travel` | 換區（不是回合） | 玩家＋角色 |
| `POST /play/v1/turns` | 送出行動（一個回合） | 玩家＋角色 |
| `GET /play/v1/turns` | 自己的回合紀錄（新到舊，分頁） | 玩家＋角色 |
| `GET /play/v1/turns/{turn_id}` | 取得一個回合的狀態與結果 | 玩家＋角色 |
| `GET /play/v1/turns/{turn_id}/events` | 該回合的 SSE 串流 | 玩家＋角色 |
| `DELETE /play/v1/turns/{turn_id}` | 取消自己的回合 | 玩家＋角色 |
| `GET /play/v1/world` | 世界層摘要 | 玩家 |
| `GET /play/v1/announcements` | 世界公告 | 玩家 |
| `POST /play/v1/support/messages` | 對客服送一則訊息 | 玩家 |
| `GET /play/v1/support/messages` | 自己與客服的對話 | 玩家 |
| `GET /play/v1/support/messages/{message_id}` | 一則訊息與它的回覆、狀態 | 玩家 |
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
| session cookie | 名稱 `__Host-seed_play`；值是 32 位元組隨機（`secrets.token_urlsafe`），**伺服器只存雜湊**；`HttpOnly`、`Secure`、`SameSite=Strict`、`Path=/`、不帶 `Domain`。閒置 24 小時、最長 7 天後失效。每位玩家最多 10 個 session，再登入時結束最久沒用的那個。 |

- **`/mcp` 的伺服器 token 與玩家 session 互不通用。** 伺服器 token 打到 `/play/v1/*` 是 `401`；玩家 session cookie 打到 `/mcp` 也是 `401`。`/health` 不變，不需憑證。
- 憑證驗證順序：framing → `Origin` → 憑證 → 成員 → 路由與方法 → 本文。與現有 `/mcp` 的順序一致，`Origin` 檢查仍在 framing 之後、所有路由與其他檢查之前。`/play/v1/auth/login` 與 `/play/v1/auth/callback` 不需憑證，但仍先過 framing 與 `Origin`（`Origin: null` 的例外見下方）。唯一跳過成員檢查的是 `POST /play/v1/auth/logout` 帶著因成員資格撤銷而失效的 session（下方「成員資格」）：只比對這一個路徑與方法，其他路由照常在成員檢查回 `403 not_member`。
- **資料範圍：玩家只能讀寫自己的玩家層。** 每個端點的資料都以 session 解出的 `player_id` 查詢。別人的回合、訊息、角色，一律回 `404`，與「不存在」的回應完全一樣，不洩漏是否存在。

**Discord 登入（內建於 seed-server）。** 不另立服務。最小流程如下，使用授權碼流程加 PKCE，scope 只要 `identify`：

1. **授權。** `GET /play/v1/auth/login`：伺服器產生隨機 `state`、PKCE `code_verifier`，以及另一個 32 位元組的隨機綁定值。`state`、`code_verifier` 與綁定值的**雜湊**一起暫存在伺服器端（5 分鐘、只能用一次；暫存的數量有上限，見下方「未完成的登入」）。綁定值本身放在短效 cookie `__Host-seed_play_oauth`：`HttpOnly`、`Secure`、`SameSite=Lax`、`Path=/`、不帶 `Domain`、`Max-Age=300`。用 `Lax` 是因為從 Discord 轉回來是跨站的頂層導覽，`Strict` 不會被送出。然後回 `302` 到 Discord 授權頁，`redirect_uri` 是設定值。
2. **回呼。** `GET /play/v1/auth/callback?code=…&state=…`：
   - 用 `state` 查暫存，一經查詢就從暫存移除（單次使用）。暫存裡要有這個 `state`、未過期，而且 `__Host-seed_play_oauth` 的值的雜湊等於與它一起暫存的那個；否則視為失敗（`state_invalid`）。使用者在 Discord 端拒絕授權也視為失敗。
   - 用 `code` 與 `code_verifier` 向 Discord 換取 token，呼叫一次「取得目前使用者」，得到 Discord 使用者 ID，然後**立即丟掉 token**。
   - **向 Discord 查詢的上限**：沒有被 Discord 接受的授權碼查詢（拒絕、`429`、逾時或 `5xx`），每個用戶端位址（取法見 §2.14）每分鐘最多 10 個、全伺服器每分鐘最多 30 個。任一上限已滿時，回呼不向 Discord 送出，直接以 `unavailable` 結束。名額在向 Discord 查詢之前佔用，只有 Discord 接受時歸還，所以正常的登入不計入，Discord 開始限流或出錯時也不會無上限地繼續送。不論是否啟用限流都生效：Discord 會封鎖送出大量無效請求的位址，封鎖後登入與成員重檢都會失效。
3. **成員檢查。** 用伺服器層保存的 Discord 應用程式憑證（機器人），查詢該使用者是否在指定的 Discord 伺服器，並取得伺服器暱稱當 `display_name`。不是成員：不建立 session，失敗原因是 `not_member`。
4. **建立 session。** 以 Discord 使用者 ID 在對照表查 `player_id`，沒有就新建。產生 session 值，**只把雜湊寫入儲存**，用 `Set-Cookie` 把原值給瀏覽器，並清掉 `__Host-seed_play_oauth`。
5. **結果轉址。** 成功與失敗都回 `302` 到網頁客戶端的設定路徑（`post_login_path`，§2.13）。失敗時帶 `?login_error=<code>`，`code` 只會是 `denied`、`state_invalid`、`not_member`、`unavailable`，不帶其他細節。轉址目標是靜態頁，不需要憑證。登入與回呼的轉址都帶 `Referrer-Policy: no-referrer`，不把帶 `code`、`state` 的網址當作來源送出。
6. **登出。** `POST /play/v1/auth/logout`（cookie 請求，適用 §2.3 的 CSRF 規則）：刪除該 session 的雜湊紀錄，回 `204`，並以 `Max-Age=0` 清掉 cookie。`csrf` 隨 session 一起失效。

Discord 應用程式的 client secret 與機器人憑證屬祕密值，不放在 `server.json`，由部署的祕密機制（環境變數或祕密檔）提供，不得出現在任何回應或日誌裡。

**未完成的登入。** `/play/v1/auth/login` 不需憑證，而限流預設關閉，所以暫存的 `state` 一律有上限，不論是否啟用限流：

- 同一個用戶端位址（取法見 §2.14）最多 8 個；全伺服器最多 1024 個。
- 新的登入進來時依序：(1) 清掉已過期的；(2) 這個位址已有 8 個時，淘汰**這個位址**最早到期的；(3) 全伺服器仍有 1024 個時，淘汰**全伺服器**最早到期的。
- 第 2 步保證一個位址大量送出登入時只淘汰自己的。第 3 步是記憶體的最後防線：許多位址同時灌滿 1024 個時，仍可能淘汰其他位址的登入。
- 被淘汰的登入回呼時是 `state_invalid`，重新登入即可。

**回呼與 `Origin: null`。** 從 Discord 轉回來是跨站的頂層 `GET` 導覽，瀏覽器通常不送 `Origin`；經過跨站轉址時，部分瀏覽器可能送出 `Origin: null`。`GET /play/v1/auth/login` 與 `GET /play/v1/auth/callback` 把只有一個、值為 `null` 的 `Origin` 視為沒有 `Origin`，照常處理；它們的防偽造靠 `state` 與 `__Host-seed_play_oauth` 的綁定加上 PKCE，不靠 `Origin`。其他不在 `allowed_origins` 的值，在這兩個路徑上仍是現有的 `403`。其他路由不接受 `Origin: null`。

**成員資格。**

- 重新檢查在**背景執行緒**進行：每位持有 session 的玩家到了 `member_recheck_seconds`（預設 6 小時）就查一次。玩家的請求只讀伺服器保存的上一次結果，**從不在請求路徑上呼叫 Discord**，所以 Discord 的抖動不會拖慢玩家的請求。每次查詢的逾時是 10 秒。
- 查到不是成員：該玩家標記為非成員，他所有的 session 失效。失效的 session 以「因成員資格撤銷」的紀錄保留到原本的到期時間，帶著它的請求**一律 `403 not_member`**（不是 `401`）；這筆紀錄沒有其他用途。唯一的例外是登出：`POST /play/v1/auth/logout` 帶著這種 session 時照常回 `204`，刪除那筆紀錄並以 `Max-Age=0` 清掉 cookie，所以被移出的玩家仍能清掉瀏覽器裡的 `HttpOnly` cookie。這種 session 拿不到 `csrf`（`GET /play/v1/session` 也是 `403 not_member`），所以這個例外**不要求 `X-Seed-CSRF`**，只要求帶 `Origin` 而且在 `allowed_origins` 裡（缺少或不在清單是 `403 csrf_failed`）；跨站頁面送不出合格的 `Origin`，最多只能替他清掉一個已失效的 cookie。三個階段的回應：登出前，其他請求是 `403 not_member`；登出回 `204`；登出之後那筆紀錄已刪，同一個 cookie（若瀏覽器沒有清掉）的任何請求是 `401`。
- **進行中的回合讓它完成**：已在 `queued` 或 `running` 的回合照常執行、提交，已開啟的該回合串流可以送完。不因此回滾。完成之後，該玩家的任何請求都被拒絕，所以他之後取不到結果；結果仍留在玩家層。
- Discord 暫時查不到（逾時或錯誤）時，沿用上一次的檢查結果，並在下個間隔再試；不因為一次查詢失敗就把玩家踢出。同一位玩家**連續 4 次**查不到（預設約 24 小時），他的 session 失效，要重新登入（登入時會再檢查一次）；每次失敗記一行日誌。這樣成員資格不會因為 Discord 長時間查不到而無限期沿用。
- **延遲上限**：重檢間隔是 `member_recheck_seconds`（預設 6 小時）；撤銷延遲（從被移出到 session 失效）另外要加上那次查詢的時間（最多 10 秒逾時）。Discord 正常時，撤銷延遲最多是一個間隔加上一次查詢時間；Discord 一直查不到時，最多是四個間隔加上第 4 次查詢的時間（預設約 24 小時）。營運可以隨時撤銷某位玩家的所有 session。

**CSRF 與 Origin。**

- 帶 `Origin` 的請求，來源不在 `allowed_origins` 就是 `403`。這是現有規則，所有路由都適用（唯一的例外是登入兩個路徑上的 `Origin: null`，見上）。部署時 `allowed_origins` 只放網頁客戶端的來源。反向代理必須把 `Origin` 原樣轉發（見 §2.14）。
- cookie 的 `POST`／`DELETE` 另外要求：(1) 必須有 `Origin`，且在 `allowed_origins` 裡；(2) 必須帶 `X-Seed-CSRF`，值等於 `GET /play/v1/session` 回的 `csrf`（綁定該 session，登出即失效）。缺任一項是 `403 csrf_failed`。
- `GET` 不改變遊戲狀態（登入兩個路徑除外：它們暫存登入、建立 session，防偽造靠 `state` 綁定與 PKCE），允許沒有 `Origin`（同源導覽不會送），有就照上面檢查。
- 有本文的請求必須是 `application/json`（否則 `415`）；這也讓跨站表單送不出去。

### 2.4 角色與狀態

**建立角色。** `POST /play/v1/character`

```json
{"name": "艾琳", "appearance": "披著灰色斗篷的旅人"}
```

- `name`：必填。先做 NFC 正規化、去頭尾空白，**長度在這之後計算**：2～24 個字元（Unicode 碼位）。規則：
  - 允許：漢字、假名（含長音符號 `ー` 與疊字符號）、拉丁字母、數字。字元範圍是伺服器內的固定表，不隨執行環境的 Unicode 版本改變。
  - **分隔符**：空格、`·`、`・`、`-`。只能出現在兩個允許的字元之間：不可在開頭或結尾，不可連續兩個（不論是否同一種）。
  - 不允許：emoji、控制與格式字元、拉丁修飾字母與上下標字母，以及上述以外的字元。
  - 在世界裡**不分大小寫唯一**。比對時先做 NFKC 與 casefold，所以全形與半形、大小寫寫法視為同一個名字（NFKC 只用於比對，不影響長度）。唯一性讓 RFC-0003 §2.4 的名稱守門能分辨玩家。
  - **保留字**不能用。內建的保留字只有兩類：(1) 世界包裡所有 NPC 的 id、名稱與 `aliases`；(2) 通用系統詞 `GM`、`Admin`、`System`。特定世界要保留的詞（例如客服的顯示名、世界觀裡的稱號、常見稱呼）一律由部署設定 `reserved_names` 加入（只增不減）。保留字同樣以 NFKC 與 casefold 比對。
- `appearance`：選填，最多 200 字元，純文字。
- 成功回 `201`、`Location: /play/v1/character`，本文是角色物件。每位玩家只有一個角色；已經有了回 `409 character_exists`；名稱已被其他玩家使用回 `409 name_taken`；格式不符或是保留字回 `422 invalid_name`（`details.reason` 為 `format` 或 `reserved`，不說明保留字清單的內容）。
- **名稱探測的上限**：`name_taken` 與 `reserved` 會透露名稱是否被使用。所以已經有角色的玩家一律先得到 `409 character_exists`，不檢查名稱；沒有角色的玩家，建立失敗（`invalid_name`、`name_taken`）每小時最多 20 次，超過回 `429 rate_limited`。這個上限不論是否啟用限流都生效，與 §2.8 「只有被接受的請求才扣額度」分開計算。
- 起始區域與起始位置由世界包決定，不由客戶端指定。
- **v1 不開放玩家自助改名、刪除或重置角色。** 營運端（GM）可以手動重置某位玩家的角色；這是營運操作，不經 `/play`，本 RFC 不定義其介面。重置依 RFC-0003 §2.7 第 4 步的順序：先在玩家檔標上「移除中」，再刪除這位玩家既有的回合紀錄（含冪等資料），再從世界的 `commits` 拿掉他，最後刪除玩家檔；所以舊的 `client_turn_id` 不再比對，啟動時的回退核對（§2.5）也不會因為世界已沒有他的提交標記而拒絕啟動。任何一步中斷，啟動與世界開啟時都跳過標著「移除中」的玩家的核對，並把剩下的步驟做完；再執行一次也可以。

`GET /play/v1/character` 回自己的角色；沒有則 `404 no_character`。

**自己的狀態。** `GET /play/v1/me`

```json
{
  "me": {
    "player_id": "p_9f2c…",
    "character": {"name": "艾琳", "appearance": "…"},
    "location": {"zone": "zone-021", "label": "北門廣場"},
    "quests": [],
    "flags": [{"id": "met_old_musician", "zone": "zone-021"}],
    "state_version": 12,
    "active_turn": null,
    "opening": null,
    "travel": {"current": "zone-021",
               "destinations": [{"zone_id": "zone-022", "name": "…", "visited": false}]}
  }
}
```

- **狀態子集**：`location`、`quests`、`flags`、`state_version` 四個欄位是「玩家狀態」，回合的 `state`（§2.5）就是這四個欄位，形狀完全相同：`quests` 是 `[{"title": …}]`，`flags` 是 `[{"id": …, "zone": …}]`，`location` 是 `{"zone": …, "label": …}`。`player_id`、`character`、`active_turn`、`opening`、`travel` 只在 `/me`。
- 內容只來自玩家層。**玩家可見的任務與旗標說明文字不在 v1**，另開 RFC。
- `quests`：這位玩家自己的任務進度，每項只有 `title`。v1 的玩家層還不記錄任務進度，所以目前一律是 `[]`；區域的任務標題在 `opening.quests`。
- `flags`：這位玩家在所有區域成立的個人旗標（`scope: player`，含 `scope: player` 的共用旗標）。每項是 `{"id": <旗標名>, "zone": <宣告它的 zone_id>}`，依 `zone`、`id` 排序。不同區域可以有同名的私有旗標（RFC-0002 §2.1 只要求共用旗標全包唯一），所以識別一個旗標要看 `id` 與 `zone` 兩個欄位；同名的兩個就是兩項。
- **v1 的 API 不列出世界旗標**：世界旗標的效果透過敘事與公開世界事件（`/world` 的 `highlights`、`/announcements`）呈現。
- `state_version`：這位玩家的玩家層版本，每個回合提交加一，換區（含營運移區）也加一。它存在共用世界的玩家層（`players/<id>.json`，RFC-0003 §2.1），不在 `<data>`。客戶端用它判斷先後，不用它做寫入條件：換區之後才收到的舊回合結果（SSE 或回合紀錄），它的 `state_version` 比換區後的 `/me` 小，客戶端保留較新的位置。
- `active_turn`：進行中（`queued` 或 `running`）的回合 id，沒有則 `null`。重新整理頁面後，客戶端靠它接回串流。
- `opening`：開場卡，物件或 `null`。`{"zone_name": …, "intro": …（最多 600 字元）, "quests": [任務標題…（最多 5 個）], "suggestions": […（最多 4 個）]}`。內容來自世界包（區域 README 的開頭引言、該區任務的標題），不呼叫模型。角色第一次所在的區域、以及每次換區之後出現；該區第一個回合**提交**後變成 `null`（回合送出、進行中或作廢時仍在）。
- `travel`：可以前往的區域，見下方「換區」。
- **單一事實來源**：所在區域、去過的區域（`travel` 的依據）、開場卡待顯示的區域與 `state_version` 都在玩家層的同一個檔裡（RFC-0003 §2.1）。換區一次原子寫入就改完所在區域、去過的區域、開場卡與 `state_version`；回合提交在同一次玩家檔寫入裡清掉那一區的開場卡。所以不論在哪裡中斷，都不會出現「人在一區，去過的區域或開場卡還是另一區」，也不需要啟動時對帳。世界存檔回退時它們跟著玩家層一起回退。
- 還沒有角色回 `404 no_character`。

**換區。** `POST /play/v1/travel`，本文 `{"zone_id": "zone-022"}`（cookie 請求，適用 §2.3 的 CSRF 規則）。

- `/me.travel.destinations` 是玩家去過的區域，加上「去過的最後一區之後的下一個開放區域」，不含目前所在的區。區域順序是世界包 `zone_id` 的排序，起始區域是最前面的開放區域；「開放」是不在 `travel.closed_zones`（§2.13）裡。「去過的最後一區」是去過的區域裡排序最後的那一區，不是最近一次去的。`closed_zones` 只擋還沒去過的區域：去過的區域之後被關閉，仍在 `destinations` 裡，可以回去。
- 成功回 `200`，本文是換區後的 `{"me": …}`（`opening` 依上面的規則出現）。
- 不在 `destinations` 裡：`422 invalid_destination`。有進行中的回合：`409 turn_in_progress`。每位玩家每分鐘最多 10 次（不論是否啟用限流），超過 `429 rate_limited`。
- 換區不是回合：不進佇列、不經模型，由伺服器裁決。營運端可以把玩家移到任何區域（不經 `/play`）。
- **提交點**：換區（含營運移區）只寫一個檔，就是這位玩家的 `players/<id>.json`，以原子替換寫入；替換成功就是換區完成。它不是回合，不動提交標記與 `previous`，也不寫 `world.json`（RFC-0003 §2.7）。寫入報錯時讀回玩家檔：已是新的區域就是完成；是舊的就是沒有換區，回 `503 server_busy`；讀不回來時同樣回 `503 server_busy`，下一次讀取（或重啟）以檔案為準；在讀回成功之前，這位玩家的回合與換區一律 `503 server_busy`，不從記憶體裡可能已過期的狀態再寫玩家檔。

### 2.5 回合

**送出行動。** `POST /play/v1/turns`

```json
{"client_turn_id": "7b0d3c1e-…", "action": "我向老樂師打聽那支笛子。"}
```

- `client_turn_id`：必填，客戶端產生的 UUID，同一位玩家 24 小時內唯一。用於斷線重送：同一個 id、同樣內容再送，回 `200` 與既有的回合（不論它是 `queued`、`running` 還是終態），不再排一次；同一個 id 但內容不同回 `409 idempotency_conflict`。
  - **檢查順序**：本文驗證之後，先做 `client_turn_id` 的比對，再檢查 `409 turn_in_progress`、其他 `503` 與額度。所以原回合還在 `queued`／`running` 時重送，得到的是 `200` 與那個回合，不是 `409 turn_in_progress`。
  - **持久化**：`client_turn_id` 與行動內容的雜湊存在回合紀錄裡（`<data>` 之下，§3），伺服器重啟後仍然比對。重啟時作廢為 `server_restarted` 的回合，用同一個 id 重送只會拿回這個作廢的回合；要重送行動，客戶端產生新的 id。
  - **比對範圍**：同一位玩家 24 小時內送出、而且回合紀錄還在的回合。超過 24 小時的紀錄不再比對，同一個 id 視為新的回合。紀錄被清除（保留期到期、筆數上限，或依玩家要求刪除，§2.12）之後也不再比對。
  - **三個期限的關係**：冪等比對 24 小時；`GET` 可查詢最近 200 個或 7 天內的回合；回合紀錄本身（含行動原文）每位玩家最多保存 300 筆（滿了先刪最舊的終態回合），最長 30 天（`action_retention_days`）。每位玩家同時只有一個回合，24 小時內要送出 300 個以上的回合才會讓最舊的冪等紀錄提前消失；那些回合早已是終態，重送的風險只在斷線當下。
- `action`：必填，NFC 正規化，去頭尾空白後 1～500 字元，不含控制字元（換行允許，最多 5 行）。不符回 `422 invalid_action`。
- 成功回 `202`：

```json
{"turn": {"id": "t_4c1a…", "seq": 13, "status": "queued", "position": 2,
          "created_at": "2026-12-19T01:23:45Z"}}
```

  並帶 `Location: /play/v1/turns/t_4c1a…`。啟用限流時另帶 §2.8 的 `RateLimit-*` 標頭。`seq` 是這位玩家自己的回合序號，每位玩家各自從 1 遞增，不反映其他玩家的活動量。
- 這個請求只做驗證、（啟用限流時）扣額度、排進佇列，**不等模型**，所以不受 `request_timeout_seconds` 影響，也不佔用 `/mcp` 的工作槽（見 §2.6）。

**回合狀態。**

| `status` | 意義 |
| :--- | :--- |
| `queued` | 在該區佇列裡等。`position` 是前面還有幾個回合（含正在執行的）；`0` 表示前面沒有，馬上開始。 |
| `running` | 正在執行（讀取世界層與玩家層、模型回應、**整回合驗證**、提交）。帶 `commit_unknown` 時表示提交狀態未知（見下）。 |
| `committed` | 已驗證並提交。結果與引擎確認的狀態在回應裡。 |
| `voided` | 作廢，沒有寫入任何東西。`error` 說明原因（§2.9 的作廢代碼）。取消也是 `voided`，原因 `cancelled`。 |

`committed` 與 `voided` 是終態。

**提交檢查、逾時與重啟。** 一個回合從送出到結束分三段，逾時、取消與重啟在每一段的效果不同：

| 階段 | 範圍 | 逾時、取消、重啟 |
| :--- | :--- | :--- |
| 決定中 | 排隊、模型回應、驗證，直到通過提交檢查 | 作廢（`queue_timeout`、`turn_timeout`、`cancelled`、`server_restarted`），什麼都沒有寫入 |
| 寫入中 | 通過提交檢查之後，直到世界回覆 | 不能取消，不因逾時或重啟而作廢；結果以世界存檔是否持有它的提交標記為準 |
| 已結束 | `committed` 或 `voided` | — |

- **決定中沒有寫入，含記憶整理**：跨日之後第一個回合算出的 NPC 記憶整理，也在回合提交之後才落盤（RFC-0003 §2.3）；所以上表「什麼都沒有寫入」包括記憶檔，作廢的回合不改任何記憶，下一個回合重新整理。
- **提交檢查**：世界在持有世界鎖、寫入任何東西之前詢問伺服器。回合仍在執行、沒有被取消、還沒到檢查期限，伺服器也沒有在停止時，伺服器先把這個回合的提交標記（RFC-0003 §2.7），連同這次提交要寫入的玩家狀態（§2.4 的四個欄位，含加一後的 `state_version`；世界此時已完成重新驗證，玩家層的內容已經確定），一起寫進回合紀錄，寫不進去就拒絕；之後回合才進入寫入中。所以不論何時停止，回合紀錄與世界存檔對「有沒有提交」的判斷一致。
- **檢查期限**：執行逾時的最後一段（`turn_timeout_seconds` 的四分之一，最多 10 秒）保留給寫入。模型呼叫在檢查期限放棄；到了檢查期限還沒通過提交檢查的回合，以 `turn_timeout` 作廢。等世界鎖的時間計入執行逾時：另一區的回合正在寫入、這個回合等到檢查期限還拿不到鎖時，提交檢查拒絕，同樣是 `turn_timeout`，什麼都沒有寫入。
- **終態先落盤再發布**：回合結束時，伺服器先把完整的終態（狀態、`narration`、`state`、`suggestions` 或錯誤）寫進回合紀錄，寫入成功之後才讓 `GET` 與串流看到它（串流的 `narration` 段落與終態事件都在這之後送出）。寫不進去時不發布記憶體裡的結果：回合維持 `running`、重試寫入，直到成功或伺服器重啟，重啟後依下方「重啟」恢復。所以已送出的終態重啟後不變。
- **寫入超過執行逾時**：回合帶 `commit_unknown` 離開執行池（不再佔名額），仍是 `running`，等世界回覆後依提交標記結束。同區的下一個回合在它寫完後才開始（世界依序處理一區的回合）。
- **提交狀態未知**：共用世界寫世界存檔失敗又讀不回時（RFC-0003 §2.7），這個回合不算提交也不算作廢：維持 `running`，回合物件帶 `"commit_unknown": {"code": "commit_unknown", "message": …}`，串流送 `commit_unknown` 事件，取消回 `409 commit_unknown`。世界從此拒絕任何提交：其他正在執行的回合（含正在等世界鎖的）在提交檢查時被拒絕，作廢為 `internal`；已在佇列的回合留在佇列、不開始執行（仍受排隊逾時限制），世界重新開啟後照常開始；世界時鐘停止推進；新回合、換區與營運的變更回 `503 server_busy`。伺服器從磁碟重新開啟世界後，以世界是否持有這個回合的提交標記判定：有就是 `committed`，沒有就是 `voided`／`internal`。
- **重啟**：啟動時，紀錄為 `queued` 或 `running` 的回合，世界持有其提交標記就是 `committed`。世界沒有持有時：紀錄裡記有提交標記（曾通過提交檢查，包括提交狀態未知的回合）的作廢為 `internal`，與上一條一致；沒有提交標記的作廢為 `server_restarted`。兩者都沒有寫入世界，用新的 `client_turn_id` 重送都是安全的。依提交標記恢復為 `committed`（或下方更正為 `committed`）的回合，欄位的來源：
  - `narration`：玩家層的對話歷史裡對這個行動的最後一個回覆（取不到時是空字串）。
  - `state`：提交檢查時與提交標記一起寫進回合紀錄的玩家狀態（上方「提交檢查」），不讀目前的玩家層。回合被誤判為作廢之後、更正之前，玩家可能已經換區（`voided` 是終態，不擋換區），玩家層已經不是提交當下的狀態；回合紀錄裡的這一份才是。
  - `finished_at`：伺服器做出這次判定（恢復或更正）的時間，不是世界寫入的時間。
  - `suggestions` 為 `[]`。
  - 開場卡已在提交的那一次玩家檔寫入裡清掉（§2.4），不必另外對齊。
- **世界存檔回退的核對**：啟動時先在記憶體裡依世界的提交標記推導每筆回合紀錄的結果（上一條「重啟」的恢復與下一條「更正」），再核對：每位玩家推導後最新一筆 `committed` 回合紀錄的提交標記，必須就是世界存檔記的這位玩家的標記（RFC-0003 §2.7 的 `commits`）。所以世界已寫入、紀錄還是 `running` 或作廢的普通當機不會被誤拒。不符表示世界存檔被放回較舊的版本，而 `<data>` 沒有一起放回；伺服器拒絕啟動並指出玩家，不改任何紀錄，也不寫回玩家檔或裁切 NPC 記憶（RFC-0003 §2.7 開啟時的第 4 步）。全部通過之後，才寫回回合紀錄的恢復與更正，以及世界開啟時的回退。否則已被回退的回合仍是 `committed`，同一個 `client_turn_id` 重送會拿到世界裡已不存在的結果。手動回退世界時，必須在伺服器停止時放回同一時間的世界存檔、玩家檔與整個 `<data>`；只回退世界不支援。沒有 `committed` 紀錄的玩家（已到期或已刪除），以及玩家檔標著「移除中」的玩家（§2.4 的角色重置做到一半），不核對。
- **啟動時的隔離與回退核對**：啟動時讀不懂的單一玩家檔案（他的回合紀錄或客服對話）會被**隔離**：超過讀取上限、不是 JSON，或不是伺服器保存的形狀。隔離是把檔案移到 `<data>` 下的隔離目錄，伺服器當作這位玩家沒有這類紀錄繼續啟動；一位玩家的紀錄壞掉，不會讓整個伺服器起不來。它與回退核對的交互：
  - 讀檔時只在記憶體裡標記「待隔離」，不移動檔案。被標記的回合紀錄不參與核對，那位玩家沒有 `committed` 紀錄，依上一條不核對。核對全部通過之後，才與其他寫回一起把檔案移到隔離目錄；核對不過就拒絕啟動，什麼都不移動，與「不改任何紀錄」一致。
  - 隔離副本屬於哪位玩家，只依它原本的檔名（路徑裡的 `player_id`）判定，不依檔案內容；§2.12 的到期與刪除依此找到副本。
  - 這不會讓 API 回報世界裡已不存在的提交：被隔離的紀錄不再被任何端點讀到，也不再做冪等比對。
  - 代價一是偵測力：只回退了世界存檔、而能看出這件事的紀錄剛好都被隔離時，這次啟動不會發現；其他玩家的紀錄仍照常核對。
  - 代價二是冪等：被隔離的回合紀錄不再做 `client_turn_id` 比對，客戶端用同一個 id 重送已提交的行動，會被當成新的回合再執行一次（§5 有這一列）。
  - 每次隔離寫一行日誌（紀錄的種類與錯誤型別，不寫玩家與路徑），供營運在啟動後檢查。被隔離的玩家在世界的 `commits` 裡有標記（也就是核對被跳過）時，日誌用另一個代碼，並在啟動摘要裡計數，讓營運知道這次啟動有未核對的玩家。隔離的副本依 §2.12 到期與刪除。
- **手動回退之後**：伺服器開始接受 `/play` 請求之前，完成三件事：使放回的所有 session 失效（玩家重新登入，登入時重新檢查成員資格）；重新執行紀錄裡完成時間不早於備份開始時間的每一筆刪除（§2.12，刪除可以重複執行）與角色重置（§2.4）；清空放回的營運指令目錄（§2.14），備份當下還沒取用的命令不再執行。這三件事在伺服器停止時以命令列直接作用於 `<data>`，或由啟動選項在開始監聽之前完成，不經執行中的伺服器取用。否則備份後已登出或已撤銷的 session 會重新生效，已刪除的資料與已重置的角色也會回到正式資料裡。所以營運端要在 `<data>` 與它的備份之外，記下每次完成的刪除與角色重置（只有 `player_id`、種類與完成時間）。這份紀錄的權限比照 `<data>`（§2.12），保存期不短於最長的備份保存期：它比備份先輪替或遺失時，回退會漏掉重做，而沒有任何檢查會發現。
- **更正**：啟動與重開時，紀錄為作廢、記有提交標記而世界持有它的回合（例如程序在寫入中途遇到無法判定的中斷），更正為 `committed`：回合物件帶 `"corrected": {"code": "corrected", "message": …}`，串流送 `corrected` 事件（§2.7；不論當時是否有人收到 `voided`）。這是終態唯一會改變的情況，而且只會從 `voided` 變成 `committed`。記有提交標記的回合，只有在依磁碟上的世界存檔確認它不持有這個標記之後才作廢；確認不了（讀不回）就維持 `commit_unknown`（仍是 `running`），這位玩家的下一個回合照「同時最多一個進行中的回合」等它判定。所以需要更正的只剩磁碟判定本身出錯的情況（例如讀到的是被換掉的舊檔）；這位玩家在更正前已用新回合提交時，世界的 `commits` 已是新標記，原回合無法再更正，維持 `voided`（§4）。
- 所以**提交標記優先於逾時、取消與重啟**：通過提交檢查的回合，不會因為逾時或重啟而被當成作廢、讓玩家重送一次；沒通過的回合什麼都沒寫入，重送是安全的。

**取得回合。** `GET /play/v1/turns/{turn_id}`

```json
{"turn": {"id": "t_4c1a…", "seq": 13, "status": "committed",
          "action": "我向老樂師打聽那支笛子。",
          "narration": "老樂師放下琴弓……",
          "state": {"state_version": 13, "location": {"zone": "zone-021", "label": "北門廣場"},
                    "quests": [], "flags": [{"id": "met_old_musician", "zone": "zone-021"}]},
          "suggestions": ["追問笛子的來歷", "向他道謝"],
          "created_at": "…", "finished_at": "…"}}
```

- `state` 是 `/me` 的「玩家狀態」子集（`state_version`、`location`、`quests`、`flags`，§2.4），形狀與 `/me` 完全相同，是這個回合**提交當下**引擎確認的狀態。`voided` 的回合沒有 `narration`、`state` 與 `suggestions`，改有 `error`（與 §2.9 的錯誤物件同形）。
- `suggestions`：建議行動，只是提示，不影響判定。0～4 個字串，每個最多 40 字元、單行。來自敘事者同一次生成的選項，逐條經過守門：RFC-0003 §2.4 對建議行動的名稱檢查（比對全部其他玩家的名稱，不看近期名單，所以選項有沒有被拿掉不透露其他玩家的所在），以及與敘事相同的「沒有魔法的區域不可寫魔法」。不過的那一條拿掉，回合照常提交。全部被拿掉就是 `[]`。客戶端可以把它做成按鈕，點了填入輸入框，不直接送出。
- 這個端點可查詢的回合紀錄保留最近 200 個或 7 天（取先到者）；之後 `404 turn_not_found`。行動原文在玩家層的保存期限是另一件事，見 §2.12。
- `GET /play/v1/turns?limit=20&before=<seq>`：自己的回合紀錄，新到舊，`limit` 最大 50。回 `{"items": [回合物件…], "next": <seq 或 null>}`，回合物件與 `GET /play/v1/turns/{turn_id}` 相同；`next` 是下一頁要帶的 `before`。供客戶端重連後補齊畫面。

**取消。** `DELETE /play/v1/turns/{turn_id}`（無本文）：

- `queued`：立即移出佇列，變成 `voided`／`cancelled`，回 `200` 與回合物件。
- `running`、還在決定中：標記取消，回 `202` 與回合物件（仍是 `running`）。回合在提交檢查時被拒絕，變成 `voided`／`cancelled`。
- 已通過提交檢查（寫入中）或已提交：`409 turn_already_committed`。提交狀態未知：`409 commit_unknown`。
- 已作廢：`409 turn_finished`。
- 啟用限流時的額度處理見 §2.8。

**併發規則（與 RFC-0003 §2.2、§2.6 一致）。**

- **每位玩家同時最多一個進行中的回合。** 還有 `queued` 或 `running` 的回合時再送：`409 turn_in_progress`，`details.turn_id` 指向它。這是封測的主要濫用防護。
- **同區序列化，不同區並行。** 佇列以玩家目前所在區域為鍵，先進先出。不同區的回合各自排隊，在模型回應期間並行；提交需要同一把世界鎖，依序寫入（RFC-0003 §2.6）。
- **名稱守門作廢的上限**：每位玩家每小時最多 20 個回合因 RFC-0003 §2.4 的名稱守門作廢（`rule_violation`，日誌代碼 `other_player`），不論是否啟用限流。達到之後，到最早那一筆滿一小時之前，送出回合回 `429 rate_limited`（帶 `Retry-After`）。建議行動被名稱檢查拿掉不計入（它比對全部玩家，不透露所在）。這限制以間接誘導反覆探測其他玩家是否近期相關的速度。計數在記憶體，重啟歸零。
- 回合提交時若世界層的 `version` 與回合開始時不同（別的回合的世界層變更，或世界時鐘推進，RFC-0003 §2.2），引擎以提交當下的世界層重新驗證；不通過則作廢，`voided`／`revalidation_failed`。伺服器**不自動重跑**，由玩家重新送出。
- 每區佇列長度有上限（預設 32）。滿了：`503 zone_busy`，帶 `Retry-After`。
- 排隊逾時（預設 120 秒）：作廢，`queue_timeout`。執行逾時（預設 90 秒，含模型回應、驗證與提交）：還在決定中的回合作廢，`turn_timeout`，並釋放佇列，下一位照常進行；寫入中的回合見上方「提交檢查、逾時與重啟」。
- **單一程序可以接受。** 伺服器重啟時，進行中的回合依提交標記判定（見上方）：沒有通過提交檢查的作廢為 `server_restarted`（通過了、世界後來沒有持有的是 `internal`），客戶端據此提示玩家重送（用新的 `client_turn_id`）；已提交的不受影響。佇列不跨重啟保存。
- 回合是交易：`committed` 之前，玩家層與世界層都沒有被改。`voided` 的回合不留下半個結果。

作廢原因（`voided` 的 `error.code`）：`cancelled`、`queue_timeout`、`turn_timeout`、`revalidation_failed`、`rule_violation`（旗標違規，或 RFC-0003 §2.4 的名稱守門檢查不過）、`model_unavailable`、`server_restarted`、`internal`（伺服器內部錯誤、提交狀態未知期間被拒絕的回合，或通過提交檢查、經世界判定為未提交的回合，含提交狀態未知與重啟時的這類回合）。

### 2.6 執行資源

- 回合由**獨立的執行池**處理（預設最多同時執行 4 個回合，可設定），不與 `/mcp` 共用 `max_concurrency` 的工作槽。這樣模型很慢時，`/mcp` 與 `/health` 不會被擠掉。
- 執行池滿了，回合留在佇列等；這是排隊，不是錯誤。
- 取消或逾時的回合，它的模型呼叫可能還在上游執行。全伺服器同時進行的回合模型呼叫（文字模型，以及記憶召回用的判斷與向量模型）最多 `model_call_factor` × `max_running_turns` 個（預設 2 × 4）；都被佔住時新回合回 `503 server_busy`。同一位玩家被放棄的呼叫還沒結束前，他的新回合也是 `503 server_busy`。
- 串流連線佔用連線數（`max_connections`）但不佔工作槽。每位玩家最多同時 2 條串流，超過回 `429 too_many_streams`。全伺服器串流上限（預設 32）獨立設定；滿了回 `503 server_busy`。
- 封測預估同時在線 20～30 人，每人通常一條串流。**預設連線預算（`max_connections` 64、串流上限 32）足夠**，封測不需要調高。這個估算假設每人一條；每人都開兩條時，16 人就會用滿 32 條，之後的串流是 `503 server_busy`（客戶端可改用輪詢）。同時在線人數預期超過約 30 人，或常見一人多分頁時，重新評估並一併調高 `max_streams` 與 `max_connections`。

### 2.7 串流（SSE）

`GET /play/v1/turns/{turn_id}/events`，回應 `Content-Type: text/event-stream; charset=utf-8`，帶 `Cache-Control: no-store` 與 `X-Accel-Buffering: no`（讓反向代理不要緩衝）。每 15 秒送一行 `: ping` 註解維持連線。

**傳輸與連線資源。**

- 回應是 HTTP/1.1，不帶 `Content-Length`、不用 `Transfer-Encoding: chunked`，以關閉連線表示結尾，所以**一定帶 `Connection: close`**，反向代理不會把這條連線放回 keep-alive 連線池。
- 串流不沿用讀取逾時的意義：每次**寫入**有自己的逾時（等於伺服器的 `read_timeout_seconds`，預設 15 秒）。寫入失敗或逾時（用戶端離開、半開連線讓緩衝區塞滿）就結束這條串流，立刻釋放它佔的 `max_streams_per_player` 與 `max_streams` 名額。對端消失但寫入仍被核心接受時，每 15 秒的 `: ping` 會持續寫入；緩衝區還沒塞滿之前寫入不會失敗，塞滿後才逾時。不論哪一種，最晚在串流的最長存活時間到時關閉。所以異常斷線不會永久佔住串流名額。

**驗證通過才送出。** 引擎先完成整個回合：模型回應、旗標與登場條件驗證、RFC-0003 §2.4 的名稱守門檢查、提交。**全部通過之後才開始送 `narration`**。串流只用來逐段送出已驗證的內容與狀態；不送暫定內容，也不需要收回。

事件：

| `event` | `data`（JSON） | 說明 |
| :--- | :--- | :--- |
| `queued` | `{"position": 2}` | 進佇列，以及位置改變時再送。位置只是前面的回合數，不含任何其他玩家的資訊。 |
| `started` | `{}` | 開始執行。 |
| `narration` | `{"segment": 0, "text": "…"}` | 一段已驗證的敘事。`segment` 從 0 遞增。只會出現在回合提交之後。 |
| `commit_unknown` | `{"code": "commit_unknown", "message": "…"}` | 提交狀態未知（§2.5）。不是終態；之後會有 `narration`…`committed` 或 `voided`。 |
| `committed` | `{"narration": "…全文…", "state": {…}, "suggestions": […]}` | 終態。`narration` 是全文，必定等於所有 `narration` 段落依序相接；`state` 與 `suggestions` 同 §2.5。 |
| `voided` | `{"error": {…}}` | 終態。`error` 是 §2.9 的錯誤物件。因為驗證在送出之前，`voided` 之前不會有任何 `narration`。 |
| `corrected` | `{"code": "corrected", "message": "…"}` | 只在回合紀錄曾為 `voided`、後來更正為 `committed` 的回合出現（§2.5），不論當時是否有人收到 `voided`。之後接 `narration`…`committed`。 |

- **串流反映回合紀錄的目前狀態，事件不另存。** 事件的 `id:` 由事件的意義決定，在一個回合裡只增不減，重啟後不變：
  - `queued` 是 1000 減去當時的 `position`（位置只會變小，id 只會變大）；`started` 是 1001；`commit_unknown` 是 1002。
  - 結束時：`voided` 是 1003；或 `narration` 從 1003 起逐段遞增，接著是 `committed`。
  - 更正的回合：紀錄已是 `committed`，串流不再含 `voided`；`corrected` 是 1004，`narration` 從 1005 起，接著是 `committed`。曾收到 `voided`（1003）的客戶端以 `Last-Event-ID: 1003` 重連，接著收到 `corrected` 與之後的事件；沒收過的客戶端第一次連線也收到 `corrected`。
  - 敘事的分段只由敘事全文依固定規則決定（每段有字數上限，盡量在行尾切開），所以重啟前後同一個 id 是同一段內容。
- 開串流或以 `Last-Event-ID` 重連時，伺服器送出「回合目前狀態」裡 id 大於 `Last-Event-ID` 的事件，之後有變化再送。所以不會重複送出已送過的事件，也不會漏掉回合目前所在的狀態與結果。中間經過的 `queued` 位置不保證每一個都送到：例如斷線期間位置從 3 變成 1，重連只拿到位置 1。第一次連線得到的就是回合的目前狀態。
- 終態事件送出後，伺服器關閉串流。已送出 `voided` 的回合之後被更正（§2.5）時，客戶端從 `GET /play/v1/turns/{turn_id}`（帶 `corrected`）或 `GET /play/v1/turns` 得知；以 `Last-Event-ID: 1003` 重開串流，會收到 `corrected` 與之後的事件。客戶端重新整理或重連時，應重新讀取最近的回合。事件可以重建到回合紀錄過期為止。
- 名稱守門維持 RFC-0003 §2.4 的**整回合檢查**：整回合敘事提到 RFC-0003 §2.4 檢查名單裡的其他玩家（近期相關的玩家，以及玩家自己在行動裡寫出的其他玩家名稱），整個回合作廢（`rule_violation`），一個段落都不送。不在名單裡的名字不檢查。因為先驗證再串流，不需要逐段檢查。
- 回合在送出 `narration` 時已經提交，所以客戶端在串流中途斷線，不會有狀態不一致的問題，用 `GET /play/v1/turns/{turn_id}` 就能取回全文與狀態。
- 客戶端也可以不用串流，輪詢 `GET /play/v1/turns/{turn_id}`（建議間隔不短於 2 秒）；兩種方式得到的終態相同。
- 串流最長存活時間是排隊逾時加執行逾時再加 30 秒（預設 240 秒）；超過就由伺服器關閉，客戶端用 `GET` 取回終態，或以 `Last-Event-ID` 重連。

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

- **只有被接受的請求才扣額度。** 被拒絕的請求（4xx、429、`turn_in_progress`、`client_turn_id` 重送）不扣。例外是「憑證驗證失敗」這一列：它計的就是被拒絕的請求，帶了 session cookie 而驗證失敗的每一次（`401`）都計入這個位址的次數；超過之後，這個位址驗證失敗的請求回 `429 rate_limited_auth`，有效的 session 照常通過，沒帶 cookie 的請求不計。換區、建立角色失敗與名稱守門作廢的常開上限（§2.4、§2.5）也不在這個規則內。
- **額度退還。** 回合作廢的原因不在玩家時，退還該回合在每分鐘與每日額度的各一次：`queue_timeout`、`turn_timeout`、`revalidation_failed`、`rule_violation`、`model_unavailable`、`server_restarted`、`internal`，以及 `queued` 時的 `cancelled`。`running` 時取消成功的回合不退還。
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
| 403 | `not_member` | 不是指定 Discord 伺服器的成員，含帶著因成員資格撤銷而失效的 session（§2.3）。登出除外，它照常 `204` 並清掉 cookie。 |
| 403 | `csrf_failed` | cookie 請求缺 `Origin`、缺或錯的 `X-Seed-CSRF`。 |
| 404 | `not_found` | 路徑不存在。 |
| 404 | `no_character` | 還沒有角色（`GET`）。 |
| 404 | `turn_not_found` | 回合不存在、已過期，**或屬於別人**。 |
| 404 | `message_not_found` | 客服訊息不存在、已過期，**或屬於別人**。 |
| 405 | `method_not_allowed` | 方法不對，帶 `Allow`。 |
| 406 | `not_acceptable` | `Accept` 不接受 JSON（串流端點不接受 `text/event-stream` 時同）。 |
| 409 | `no_character` | 還沒有角色就呼叫需要角色的寫入端點：`POST /play/v1/turns`、`DELETE /play/v1/turns/{turn_id}`、`POST /play/v1/travel`。在共通的憑證、成員、CSRF 與本文檢查之後，先於需要角色的業務判斷（例如 `turn_not_found`、`invalid_destination`）。客服訊息不需要角色。 |
| 409 | `character_exists` | 已經有角色。 |
| 409 | `name_taken` | 角色名稱已被其他玩家使用。 |
| 409 | `turn_in_progress` | 已有進行中的回合。`details.turn_id`。 |
| 409 | `idempotency_conflict` | 同一個 `client_turn_id`，內容不同。 |
| 409 | `turn_already_committed` | 取消時回合已通過提交檢查（寫入中）或已提交。 |
| 409 | `turn_finished` | 取消時回合已作廢。 |
| 409 | `commit_unknown` | 取消時回合的提交狀態未知（§2.5）。 |
| 409 | `message_in_progress` | 上一則客服訊息還在等回覆（§2.11）。 |
| 411 | `length_required` | 有本文但沒有 `Content-Length`（路由內才判斷的情況）。 |
| 413 | `payload_too_large` | 本文超過 `/play` 的上限。 |
| 415 | `unsupported_media_type` | 本文不是 `application/json`。 |
| 422 | `invalid_name` | 角色名稱不合規則，或是保留字（`details.reason`）。 |
| 422 | `invalid_action` | 行動文字為空、太長或含控制字元。 |
| 422 | `invalid_message` | 客服訊息為空或太長。 |
| 422 | `invalid_destination` | 換區的目的地不在 `/me.travel.destinations`。 |
| 429 | `rate_limited_minute` | 啟用限流時：每分鐘額度用完。 |
| 429 | `rate_limited_daily` | 啟用限流時：每日額度用完。 |
| 429 | `rate_limited` | 啟用限流時：讀取、建立角色超額。不論是否啟用限流：換區每分鐘超過 10 次，建立角色每小時失敗超過 20 次（§2.4），或一小時內已有 20 個回合因名稱守門作廢（§2.5）。 |
| 429 | `rate_limited_auth` | 啟用限流時：同一位址憑證驗證失敗太多次。 |
| 429 | `too_many_streams` | 這位玩家的串流連線已達上限（不論是否啟用限流）。 |
| 500 | `internal` | 伺服器內部錯誤；本文不說明原因，只有 `request_id`。 |
| 503 | `zone_busy` | 該區佇列已滿。帶 `Retry-After`。 |
| 503 | `server_busy` | 工作槽、連線、串流或模型呼叫名額用完；伺服器正在停止或重新開啟世界。帶 `Retry-After`。 |
| 503 | `world_paused` | 世界暫停（維護中）。帶 `Retry-After`（可估才帶）。 |
| 503 | `support_unavailable` | 客服服務沒有設定或沒有回應。 |

作廢原因（清單在 §2.5）放在回合的 `error` 裡，是回合的結果，不是這次 HTTP 請求的錯誤：`GET` 一個作廢回合是 `200`，`status` 為 `voided`。它們使用同一個錯誤物件格式。其中作廢原因 `internal` 與上表 HTTP `500` 的 `internal` 同名：前者是回合因伺服器內部原因作廢，後者是這次請求本身失敗。

### 2.10 世界公告與世界層摘要

**`GET /play/v1/world`**：世界層摘要，所有玩家看到的內容一樣。

```json
{"world": {"world_id": "world-001", "version": 481,
           "clock": {"day": 12, "period": "dusk"}, "weather": "drizzle",
           "highlights": [{"id": "a_91", "at": "…", "text": "…"}]}}
```

- 只含 `audience: world` 的內容：世界時鐘與週期、天氣、最近的公開世界事件（最多 10 筆，由引擎產生玩家可讀的短句）。各區的時段與天氣各自推導（RFC-0003 §2.2）；這裡的 `period` 與 `weather` 是起始區域的，`day` 全世界相同（各區主週期長度一致）。
- 公開世界事件與私人行動紀錄各自保留最新的 1000 筆（RFC-0003 §2.4），所以玩家多、回合多，也不會把 `highlights` 與 `/announcements` 的 `world_event` 洗空。
- **不含** NPC 的位置與作息、世界旗標的清單（v1 不列出世界旗標，§2.4），也不含線上玩家名單或人數。這些要靠遊玩發現，或另開 RFC。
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
- 客戶端自己保存游標。這個端點不會移動引擎內玩家層的「公開世界事件游標」（RFC-0003 §2.4），那個游標只由回合提交推進。
- **公開世界事件不寫出觸發的玩家。** 事件文字不含觸發者的名稱，即使該事件本身是公開的；引擎內的公開事件也一樣（RFC-0003 §2.3 的白名單，也不含任務檔的觸發說明），所以其他玩家的回合與公告都不會得知是誰。世界事件的內部欄位（`actor`、`zone`，RFC-0003 §2.4）不出現在 `/world` 與 `/announcements`。需要記錄誰做了什麼的事件（例如「首殺」紀錄）不在本 RFC，交給相關 RFC 處理。

### 2.11 客服（Support）

這一節定義客服的路由、身分與資料範圍；客服的個性與口吻是部署的事，不在本 RFC。

- **顯示名與可用狀態**：客服在客戶端的名稱由部署設定 `play.support.display_name` 決定（1～24 字元，預設「客服」）。`GET /play/v1/session` 的 `support` 回給客戶端顯示名，以及客服是否開放（`available`；`false` 時送訊息是 `503 support_unavailable`）：

  ```json
  {"session": {"player_id": "p_9f2c…", "display_name": "…", "csrf": "…", "has_character": true,
               "limits": null, "support": {"available": true, "display_name": "客服"}}}
  ```

  客戶端不內建任何客服名稱。想讓玩家不能用這個名字當角色名時，部署端把它加進 `reserved_names`（§2.4）。

- 客服**走 `/play`**，沒有另外的管道。`POST /play/v1/support/messages`，本文 `{"client_message_id": "<uuid>", "text": "…"}`，`text` 1～1000 字元。回 `202`，`{"message": {"id": "m_…", "status": "pending"}}`。同一個 `client_message_id` 重送的規則同 §2.5。
- **訊息物件**：`{"id": "m_…", "at": "…", "text": "…", "status": "pending" | "answered" | "failed", "reply": "…" 或 null, "error": {…} 或 null}`。`reply` 只在 `answered` 時有值，`error`（§2.9 的錯誤物件）只在 `failed` 時有值。
- `GET /play/v1/support/messages?after=<cursor>&limit=20`：自己與客服的對話，由舊到新。回 `{"items": [訊息物件…], "next": "<cursor>"}`，每一筆都帶 `status` 與 `reply`／`error`。
- `GET /play/v1/support/messages/{message_id}`：單一訊息，`{"message": 訊息物件}`。不存在、已過期或屬於別人都是 `404 message_not_found`，回應完全相同。不用串流的客戶端可以輪詢這個端點（建議間隔不短於 2 秒）。
- `GET /play/v1/support/messages/{message_id}/events`：該則訊息的回覆串流，格式與 §2.7 相同；事件名稱 `reply`（`{"segment": n, "text": "…"}`）、`done`（`{"text": "…全文…"}`）、`failed`（`{"error": {…}}`）。不存在或屬於別人時是 `404 message_not_found`。
- 每位玩家同時只有一則等待回覆的訊息，還有一則 `pending` 時再送是 `409 message_in_progress`。180 秒沒有回覆的訊息變成 `failed`。全伺服器同時產生的客服回覆最多 8 則，不論是否啟用限流，所以未啟用限流時客服的模型用量也有上限。**滿了不排隊**：第 9 則的 `POST /play/v1/support/messages` 直接回 `503 server_busy`（帶 `Retry-After`），不建立訊息、不扣額度，也不佔用「同時一則」；客戶端稍後用同一個 `client_message_id` 重送。所以不會有排在內部佇列裡、還沒開始就先耗掉 180 秒的 `pending`。
- 伺服器轉給客服後端的身分只有：`player_id`、`display_name`、角色名稱（若有）、客戶端回報的語系。
- **內建客服（選用）**：部署設定 `play.support.persona_file` 且有文字模型時，伺服器以模型回答。輸入只有人格檔、這位玩家自己可見的資料（自己的狀態、回合、世界公開摘要與公告）與他自己先前的客服對話；沒有工具、沒有其他玩家的資料。回覆最多 2000 字元。回覆裡出現其他玩家的名字時，**遮蔽那個詞**（換成 `＊＊`，每處一個），回覆照常 `answered`，不作廢。內建客服的輸入本來就沒有其他玩家的資料，命中多半是常用詞或數字剛好與某個角色名相同；改為作廢的話，叫「問題」或 `20` 的玩家會讓含這些詞的回覆對所有人都失敗，重送也一樣。這裡比對的是**所有**其他玩家的名字，正規化與比對規則都與名稱守門相同（RFC-0003 §2.4）：含拉丁字母或數字的名稱要對齊詞邊界（叫 `Ann` 的玩家不會遮蔽 `Annual`；叫 `on` 的不會遮蔽 `session`、`login`；叫 `20` 的不會遮蔽 `2026`），其他文字以子字串比對。它不用 RFC-0003 §2.4 的近期名單：客服沒有回合事件，也不影響世界。遮蔽發生在送出之前，串流的 `reply` 片段與 `done` 全文都是遮蔽後的文字（串流逐段送出時，跨段的名稱以整段緩衝後比對，不先送出未比對的字）。日誌只記遮蔽的次數，不記名字。人格檔整份放進模型的系統提示，對玩家不是祕密；不要放憑證或內部資訊。人格檔不進程式庫，程式庫只附中性範例。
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
  - 守門作廢的回合記一行：代碼（`other_player`、`plan` 或 `flag_or_cast`）與回合、請求、區域的 id，不記名字與敘事。
- **行動原文保存 30 天。** 回合紀錄保存行動原文與回合結果，到期刪除；啟動時因損毀而隔離的回合紀錄與客服對話副本（隔離的條件見 §2.5），從隔離時起同樣 30 天到期刪除；NPC 記憶裡這位玩家那一組的 `consolidation.md` 備份，每一筆從寫入起 30 天到期刪除（下一條）；共用世界玩家層裡各區的對話歷史、規劃歷史（`planner_history`，含行動原文，RFC-0003 §2.1）、各區上一次的規劃摘要與結果，以及各區的上一段敘事也依回合時間到期，包括玩家檔裡回合前狀態（`previous`，RFC-0003 §2.7）裡的那一份。
- **NPC 記憶裡的玩家原話**：NPC 的 `told` 記憶事件會保存玩家說過的話（`玩家說：「…」`，`audience: player:<自己>`）。事件帳裡的 `told` 是遊戲狀態的一部分，**不隨 30 天到期**，依 NPC 層級的記憶上限與整理規則保留；只有這位玩家自己的回合召回得到（RFC-0003 §2.3）。被整理或 `forget` 移出事件帳的原話，只留在那一組的 `consolidation.md`（改前備份）裡；備份不是遊戲狀態，每一筆從寫入起 **30 天到期刪除**，所以移出事件帳的原話最多再保留 30 天。
- **玩家可以要求刪除**自己的資料：向營運提出，由營運端刪除，v1 沒有自助刪除的端點。
  - **刪除範圍**：回合紀錄（行動原文與敘事）、客服對話、啟動時因損毀而隔離的這兩類檔案的副本、玩家層裡各區的對話歷史、規劃歷史（`planner_history`）、上一次的規劃摘要與結果，以及上一段敘事（含 `previous` 裡的），以及**所有 NPC 記憶中 `audience: player:<這位玩家>` 的那一組**（RFC-0003 §2.3：含 `told` 原話、依據它們的推論與核心印象行，以及那一組的整理紀錄 `consolidation.md`，整理與 `forget` 寫在裡面的改前備份含他的原話）。
  - **不刪除的**：角色（名稱與外觀）；玩家紀錄裡的 Discord 使用者 ID 與 `player_id` 的對照（角色還在，要靠它辨識同一位玩家），以及登入時取得的 Discord 伺服器暱稱（`display_name`）；已提交的旗標與狀態；世界事件紀錄裡他自己的私人事件（區域、旗標 id 與內部的 `actor`，不含名稱與原話；私人事件只保留最新的 1000 筆，RFC-0003 §2.4）；`audience: world` 的事件與公開世界事件。公開內容依 RFC-0003 §2.3 的白名單，不含玩家的名稱與原話，所以刪除之後，NPC 的世界記憶裡沒有「這個人何時在何地」。
  - 任何一步沒有完成，營運端得到「未完成」與停在哪一步，不會回報成功；再執行一次即可。
  - 部署端對 `<data>` 的備份不在這個刪除範圍內，依備份自己的保存期輪替；部署文件要寫明這個期限。備份含 Discord 使用者 ID 對照與 CSRF 金鑰（§3），要與 `<data>` 同等保護。用備份回退時，完成時間不早於備份開始的刪除與角色重置要重新執行（§2.5「手動回退之後」）。
  - **在途的作業**：刪除開始前，先停止受理這位玩家的新回合與客服訊息，等他進行中的回合結束（寫入中的回合連同它的 NPC 記憶寫完），並把等待中的客服訊息改成 `failed`、不再寫回回覆。**別的玩家觸發的整理**也會寫他那一組（RFC-0003 §2.3：某區跨日後任何玩家的第一個回合整理該區每個 NPC 的每一組）：刪除先把他標為「刪除中」，再逐一取得他每一組的鎖（等正在寫那一組的整理或裁切寫完）並刪掉。裁切在同一把鎖內讀取並寫回；整理不在鎖內讀取，所以寫回前取鎖驗版本（RFC-0003 §2.3：每一組有建立時的隨機識別與寫入次數），看到「刪除中」、那一組已刪，或版本已不是讀取時的那一個（例如刪除後被他的新回合重建），就丟棄結果、不寫回。之後才回報完成或未完成，再恢復受理。所以回報完成時，刪除前開始的作業，不論是誰觸發的，都已無法再寫回刪除範圍內的資料。
- 除此之外不保存玩家的私人資料：不存 Discord OAuth token、電子郵件、頭像；Discord 使用者 ID 只存在 `player_id` 的對照表裡；Discord 伺服器暱稱存在玩家紀錄裡，並作為 `display_name` 轉給客服後端（§2.11）。
- **送到模型服務的內容**：行動、對話歷史與召回的記憶會送到部署設定的文字模型服務；內建客服另外送出客服訊息與 §2.11 列出的身分欄位。模型服務端的保存規則由部署選用的服務決定，部署端應告知玩家。
- **`<data>` 的權限**：`<data>` 之下的目錄只有伺服器的使用者能讀寫（目錄 `0700`、檔案 `0600`）。共用世界的存檔（世界存檔、玩家檔與 NPC 記憶，含世界事件的內部欄位 `actor`、`zone`）的權限與備份保護比照 `<data>`。
- 憑證只存雜湊。session 的原值只在建立時給瀏覽器一次。

### 2.13 設定

新增一組 `play` 設定（`server.json` 內的一個物件），預設**不啟用**：

| 鍵 | 預設 | 說明 |
| :--- | :--- | :--- |
| `enabled` | `false` | 啟用 `/play`。 |
| `max_body_bytes` | `8192` | `/play` 的本文上限。 |
| `max_running_turns` | `4` | 同時執行的回合數。 |
| `model_call_factor` | `2` | 全伺服器同時進行的回合模型呼叫上限是它乘以 `max_running_turns`（1～8，§2.6）。 |
| `zone_queue_max` | `32` | 每區佇列長度。 |
| `queue_timeout_seconds` | `120` | 排隊逾時。 |
| `turn_timeout_seconds` | `90` | 執行逾時。 |
| `max_streams`、`max_streams_per_player` | `32`、`2` | 串流上限。 |
| `session_idle_seconds`、`session_max_seconds` | `86400`、`604800` | 玩家 session。 |
| `member_recheck_seconds` | `21600` | 重新檢查 Discord 成員資格（6 小時）。 |
| `action_retention_days` | `30` | 行動原文與回合紀錄的保存天數。 |
| `support_retention_days` | `30` | 客服對話的保存天數。 |
| `reserved_names` | `[]` | 額外的保留角色名；與內建清單（NPC 的 id、名稱與 `aliases`，以及 `GM`、`Admin`、`System`）合併。特定世界的保留字（含客服顯示名、常見稱呼）放這裡。 |
| `world_clock_seconds`、`world_clock_minutes` | `60`、`1` | 世界時鐘的流速：每 `world_clock_seconds` 秒推進 `world_clock_minutes` 分鐘；`0` 分鐘讓時鐘停止（RFC-0003 §2.2）。 |
| `name_guard_window` | `200` | 名稱守門查看的「近期」範圍：世界事件紀錄裡**私人事件**最新的筆數（RFC-0003 §2.4；公開事件不計）。至少 `1` 的整數，否則拒絕啟動。設成 `1` 幾乎等於沒有近期名單，只剩「行動文字裡的名字」一項仍檢查；守門本身沒有關閉的設定。 |
| `travel.closed_zones` | `[]` | 換區不開放的 `zone_id`（§2.4）；列了世界包裡沒有的區域，或全部關閉時拒絕啟動。 |
| `support.display_name` | `"客服"` | 客服在客戶端的顯示名（1～24 字元），由 `GET /play/v1/session` 回給客戶端（§2.11）。 |
| `support.persona_file` | 無 | 內建客服的人格檔（§2.11）；不設就沒有內建客服。檔案放在部署的祕密目錄，只有伺服器的使用者能讀。 |
| `trusted_proxies` | `[]` | 可信的反向代理位址。封測部署設為 `["127.0.0.1"]`。 |
| `rate_limits.enabled` | `false` | 啟用 §2.8 的限流。 |
| `rate_limits.turns_per_minute`、`rate_limits.turns_per_day` | `6`、`200` | 啟用時的回合限額。 |
| `rate_limits.daily_reset_timezone` | `"UTC"` | 啟用時每日額度的重置時區。 |
| `rate_limits.reads_per_minute`、`rate_limits.characters_per_hour`、`rate_limits.auth_failures_per_minute` | `120`、`5`、`20` | 啟用時的讀取、建立角色與憑證失敗限額。 |
| `rate_limits.support_per_minute`、`rate_limits.support_per_day` | `6`、`100` | 啟用時的客服限額。 |
| `auth.discord_client_id`、`auth.discord_guild_id` | 無 | Discord 應用程式 ID 與指定的伺服器 ID。 |
| `auth.redirect_uri`、`auth.post_login_path` | 無 | OAuth 回呼位址，以及登入後轉址的網頁路徑。`post_login_path` 必須是本站的路徑：以單一個 `/` 開頭，不以 `//` 開頭，不含查詢（`?`）、片段（`#`）、反斜線、空白與控制字元，只用 ASCII；否則拒絕啟動，避免成為開放轉址。 |

Discord 的 client secret 與機器人憑證不屬於這個物件（見 §2.3），也不得出現在這份設定的回應或日誌裡。

**啟動時的必檢條件**：`play.enabled` 為 `true` 時，下列任何一項不成立就拒絕啟動，錯誤訊息指出是哪一鍵（不引用祕密的值）。這些與現行的跨欄位檢查（例如 `max_connections` 至少是 `max_concurrency`）一起在開始監聽之前做：

1. 伺服器的 `allowed_origins` 不是空的。是空的時，所有 cookie 的 `POST`、`DELETE` 都會是 `403`。
2. Discord 的必填項齊備：`auth.discord_client_id`、`auth.discord_guild_id`、`auth.redirect_uri`、`auth.post_login_path` 都合乎上表的格式；兩個祕密（client secret 與機器人憑證）從部署的祕密來源讀得到、不是空的。
3. `max_streams` 小於伺服器的 `max_connections`，滿載的串流不會把 `/health`、`/mcp` 與一般的 `/play` 請求餓死。
4. `zone_queue_max` 不超過 999，讓 §2.7 的 `queued` 事件 ID（`1000 - position`）不會是 0 或負數。

### 2.14 反向代理與部署

- **拓撲。** 對外的 TLS 終止於 VM 上的通道端點；通道把請求轉給本機的反向代理；反向代理再轉給 seed-server。seed-server 只收來自本機反向代理的連線。`/mcp` 不經反向代理對外。
- **`trusted_proxies` 只信任 `127.0.0.1`。** 用戶端位址只從 `trusted_proxies` 送來的 `X-Forwarded-For` 取（取最右邊一個不屬於 `trusted_proxies` 的位址）；其他來源的 `X-Forwarded-For` 一律忽略。
- **通道要用自己看到的對端位址設定 `X-Forwarded-For`**：覆寫用戶端送來的值，或把對端位址附加在最後；反向代理再附加它看到的對端。只原樣轉發用戶端自帶的 `X-Forwarded-For`，位址就可以偽造，「每個位址」的上限（§2.3、§2.8）就不成立。
- **位址的計算單位**：IPv4 是一個位址；IPv6 以 `/64` 為一個位址（一個主機通常擁有整個 `/64`）；IPv4 對映的 IPv6 位址當作它的 IPv4。
- **取不到可信的用戶端位址時**（`X-Forwarded-For` 裡沒有不屬於 `trusted_proxies` 的位址），用戶端位址就是反向代理的位址，所有請求算同一個位址，伺服器記一行警告。這樣只會變嚴，不會變寬。
- **`Origin` 必須原樣轉發。** 反向代理不得移除、改寫或補上 `Origin`；§2.3 的 CSRF 與來源檢查依賴它。
- 反向代理對 SSE 端點要關閉緩衝（`X-Accel-Buffering: no` 已帶），讀取逾時要大於串流的最長存活時間（預設 240 秒，§2.7）。
- **前段的日誌**：通道與反向代理的存取紀錄不得記查詢字串（回呼的網址帶 `code` 與 `state`），也不記 cookie。seed-server 自己的紀錄規則見 §2.12。
- **營運操作的信任邊界**：重置角色、移區、刪除資料、撤銷 session、公告與暫停，都只透過伺服器主機上的命令列，以伺服器的使用者寫入 `<data>` 底下的指令目錄，由執行中的伺服器取用；不經網路、不經 `/play`。能執行它們的，就是能讀寫 `<data>` 的人。
- 因為 TLS 在代理之前終止，`Secure` cookie 對瀏覽器仍然成立；代理要確保對外只有 HTTPS。

## 3. 相容性與遷移影響（Compatibility & Migration）

- **`/mcp`**：路由、伺服器 token、session、回應完全不變。玩家 session 不能用在 `/mcp`，伺服器 token 也不能用在 `/play/v1/*`（啟用時）。
- **`/health`**：不變，不需憑證，不受玩家限流影響。
- **`/assets`**：維持 `501`。
- **未啟用 `/play`（預設，包含單人本機模式）**：行為與現在完全一樣，`/play` 與其下路徑需要伺服器 token，回 `501`。單人遊玩不需要這組 API，也不需要 Discord 設定。
- **啟用後**：`/play/v1/*` 改用玩家 session，不再要求伺服器 token；`/play` 其他路徑回 `404`。
- **現有檢查**：framing、`Origin`、`Content-Length`、header 區塊上限都照舊；`Origin` 檢查仍在 framing 之後、所有路由與其他檢查之前。唯一的新例外是登入兩個路徑的 `GET` 接受 `Origin: null`（§2.3）。
- **新增設定**：`server.json` 的 `play` 物件是新的已知鍵；沒有它時等於未啟用。其他鍵不變。限流預設關閉，所以啟用 `/play` 不會同時啟用任何額度。
- **存檔**：玩家層與世界層沿用 RFC-0003 的 `the-seed/player-save/v1`、`the-seed/world-save/v1`。本 RFC 另在 `<data>` 之下保存下列資料，不進世界包也不進存檔，重啟後仍然有效：
  - 玩家紀錄：`player_id` 與 Discord 使用者 ID 的對照、Discord 伺服器暱稱（`display_name`）、角色、成員檢查的結果。去過的區域、開場卡與 `state_version` 不在這裡，在共用世界的玩家檔（§2.4）。
  - 伺服器產生的 CSRF 金鑰（用來導出各 session 的 `csrf`）。
  - session 的雜湊，含因成員資格撤銷而保留的紀錄（§2.3）。
  - 每位玩家的回合紀錄：`client_turn_id` 與行動內容的雜湊（冪等比對）、行動原文、敘事、狀態、提交標記（§2.5）。
  - 客服對話，含 `client_message_id`（§2.11）。
  - 營運公告，以及營運命令的指令目錄（§2.14）。
  - 啟用限流時的每日額度計數。

  保存期限見 §2.5、§2.11、§2.12，權限見 §2.12。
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

- **誤判作廢之後的新提交**：記有提交標記的回合只在依磁碟確認後才作廢（§2.5），但磁碟判定本身出錯（例如讀到被換掉的舊世界存檔）時，玩家可能已用新回合提交；世界的 `commits` 換成新標記之後，原回合無法再更正，維持 `voided`，它的行動可能已執行兩次。這需要磁碟內容被換掉，屬於手動回退的操作錯誤，本 RFC 不另行防範。
- **首字延遲**：因為整回合驗證通過才開始送，玩家要等完整的模型回應與驗證才看到第一個字；串流只是逐段送出已驗證的內容，不縮短等待。客戶端要顯示「排隊中」「處理中」的狀態。封測先量測等待時間。
- **單一程序**：佇列、串流都在記憶體，只支援單一 seed-server 程序（啟用限流時，視窗也在記憶體）。封測可以接受；重啟會作廢還沒通過提交檢查的回合，回報 `server_restarted`，玩家重送即可；已通過的依提交標記判定（§2.5）。要多程序時需另外設計共享狀態。
- **連線數**：串流占用連線。預估同時在線 20～30 人，預設 `max_connections`（64）與串流上限（32）足夠。人數成長超過約 30 人時要重新評估，並一併檢查 `pids_limit`（見 `server/README.md`）。反向代理的讀取逾時要大於串流的最長存活時間。
- **佇列公平性**：先進先出，一位玩家不會佔兩個位置（同時一個回合），但熱門區域人多時排隊仍會長。RFC-0003 已列為風險。
- **未設額度**：封測不設回合額度，單一玩家仍可在回合間隔連續送出，消耗模型資源。濫用防護只靠同時一個回合與佇列／逾時上限；若封測發現有人濫用，可以直接啟用 §2.8 的限流，不必改程式。
- **成員資格的延遲**：Discord 正常時，被移出 Discord 伺服器的玩家最多在 6 小時加上一次查詢時間（最多 10 秒）內仍可用舊 session；Discord 一直查不到時最多約 24 小時加上查詢時間（§2.3）。被偵測到後進行中的回合會完成，之後的請求一律 `403 not_member`。營運可以直接撤銷某位玩家的所有 session。
- **守門檢查的誤判與探測**：見 RFC-0003 §2.4、§4：輸入端隔離為主，守門只查近期相關的玩家與行動文字裡寫出的名字，含拉丁字母或數字的名稱對齊詞邊界。以間接誘導讓模型拼出名字、看回合是否作廢，仍可能得知某位玩家近期是否在這一區；這是殘留風險。每小時 20 個的常開作廢上限（§2.5）只限制「是」（作廢）的次數，照常提交的「否」不計次；建議行動比對全部玩家，不是這條通道。誤殺累積到上限時，這位玩家最多一小時送不出回合；營運可以從回合紀錄的行動原文找出撞名的詞，加進 `reserved_names`，必要時重置撞名的角色。誤殺的回合記錄 `rule_violation`（啟用限流時退還額度）；伺服器日誌只記代碼與 id，不記名字與敘事。部署端可以用 `reserved_names` 擋掉常見稱呼當角色名。
- **OAuth 回呼的攻擊面**：`state` 單次使用並綁定瀏覽器 cookie，加上 PKCE；OAuth token 換完使用者 ID 就丟，不保存。未登入的人也能拿到合法的 `state` 再帶假的授權碼打回呼，所以向 Discord 查詢的次數有常開的上限（§2.3），避免伺服器位址被 Discord 封鎖。「每個位址」的上限依賴通道正確傳遞用戶端位址（§2.14）。取捨：全伺服器的上限可以被用來擋住所有人的新登入（幾個位址每分鐘各送 10 個假授權碼即可；取不到位址、全部算同一個位址時 10 個就夠）。已登入的 session 不受影響；這是為了不讓伺服器被 Discord 封鎖而接受的代價，封測依實際情況評估是否調高。
- **客服入口擴大攻擊面**：客服的資料範圍限制在玩家自己可見的內容與世界公開資料（§2.11）；客服能做什麼不在這裡定義。內建客服的名稱檢查比對所有玩家名稱，請客服複述某個詞、看它有沒有被遮蔽，可以得知它是不是某位玩家的名字。這與 `name_taken` 及 RFC-0003 §2.4 的建議行動同級、不含位置，敏感度低；速度受客服「同時一則」與回覆時間限制。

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
| 回呼帶 `Origin: null` 且 `state` 正確 | 照常建立 session |
| 登入兩個路徑以外的路由、或登入路徑的非 `GET` 方法帶 `Origin: null`；登入路徑帶兩個 `Origin` 標頭 | 都是現有的 `403` |
| 同一位址連續開始 9 個登入（全伺服器未滿） | 該位址最早的登入被淘汰（回呼時 `state_invalid`），其他位址的不受影響 |
| 全伺服器已有 1024 個未完成且未過期的登入，一個還不到 8 個的位址再開始一個 | 淘汰全伺服器最早到期的那個；總數不超過 1024 |
| 全伺服器已有 1024 個，位址 A 已有 8 個（全伺服器最早到期的那個屬於 B），A 再開始一個 | 只淘汰 A 自己最早的那個，B 的登入不受影響；總數仍是 1024 |
| 同一位址在 1 分鐘內以合法的 `state` 帶入 11 個沒有被 Discord 接受的授權碼（拒絕、`429`、逾時或 `5xx`；未啟用限流） | 第 11 個起不向 Discord 送出，`login_error=unavailable`；全伺服器上限未滿時，其他位址的正常登入不受影響 |
| 登入與回呼的轉址 | 帶 `Referrer-Policy: no-referrer`；`__Host-seed_play_oauth` 帶 `Path=/`、不帶 `Domain` |
| Discord 成員查詢逾時 | 玩家的請求不等待、照常回應；沿用上次結果；連續 4 次後 session 失效 |
| 不是成員的 Discord 帳號登入 | `302` 回網頁客戶端，`login_error=not_member`，不建立 session |
| 已登入的玩家被移出 Discord 伺服器，重新檢查之後 | 進行中的回合完成並提交；所有 session 失效，之後帶舊 session 的請求是 `403 not_member`（不是 `401`），登出除外（下方） |
| cookie `POST` 沒有 `Origin`／缺 `X-Seed-CSRF`／`Origin` 不在清單 | 前兩者 `403 csrf_failed`（JSON）；`Origin` 不在清單是現有的 `403` 單行文字，在憑證檢查之前；都不排入回合 |
| 任一路由帶不允許的 `Origin` | `403`，在憑證檢查之前 |
| 反向代理轉發後 `Origin` 的值 | 與瀏覽器送出的原值相同 |
| `X-Forwarded-For` 來自 `127.0.0.1` 以外的位址 | 忽略；來自 `127.0.0.1` 時取最右邊一個不屬於 `trusted_proxies` 的位址 |
| A、B 各建立角色，B 取同名（含大小寫不同、全形與半形不同） | `409 name_taken`；A 再建立一次 `409 character_exists` |
| 角色名稱為 1 個字元、25 個字元、含 emoji 或控制字元 | `422 invalid_name`，`details.reason` 為 `format` |
| 角色名稱為任一 NPC 的 id、名稱或 `aliases`，或 `GM`、`Admin`、`System`（含大小寫、全形變化），或 `reserved_names` 內的名字 | `422 invalid_name`，`details.reason` 為 `reserved` |
| 角色名稱在 NFC 正規化、去頭尾空白之後，以 `·`、`・`、`-` 開頭或結尾，或含連續兩個分隔符 | `422 invalid_name`，`details.reason` 為 `format`（原始值頭尾的空白會先被去掉，不算分隔符） |
| 沒有角色的玩家 1 小時內第 21 次建立失敗（未啟用限流）；已有角色的玩家以任何名稱建立 | 前者 `429 rate_limited`；後者一律 `409 character_exists`，不檢查名稱 |
| 角色名稱在 NFC 後是 24 個字元、NFC 前較長（含組合用音標） | `201` |
| `GET /play/v1/session` | `support.display_name` 是 `play.support.display_name` 的值（未設定時「客服」）；客服沒有設定時 `support.available` 為 `false` |
| 角色名稱為合規的中文、日文假名、拉丁字母、數字混合，長度 2 與 24 | `201` |
| 玩家嘗試改名、刪除、重置角色 | 沒有對應端點，`404`／`405`；營運端手動重置後，該玩家可重新建立角色 |
| `GET /play/v1/me` | `quests` 是 `[]`；`flags` 每項只有 `id` 與 `zone`，沒有說明文字；不列世界旗標 |
| 玩家去過 `zone-b` 之後，`zone-b` 被加進 `travel.closed_zones` | `zone-b` 仍在 `destinations`，可以回去；沒去過的關閉區域不在 |
| 兩個區域各有同名的私有旗標，玩家都成立了 | `flags` 裡是兩項，`zone` 不同 |
| 角色建立後第一次 `GET /play/v1/me`；該區第一個回合提交後 | `opening` 是開場卡；提交後變 `null`（進行中或作廢時仍在） |
| `POST /play/v1/travel` 到 `destinations` 裡的區域／不在裡面的區域／回合進行中 | `200` 與新的 `/me`（含 `opening`）／`422 invalid_destination`／`409 turn_in_progress` |
| A 以 B 的 `turn_id` 呼叫 `GET`、`/events`、`DELETE` | 都是 `404 turn_not_found`，與不存在的 id 回應相同 |
| A 與 NPC 私下說了一個祕密，B 讀 `/me`、`/world`、`/announcements`、自己的回合 | 沒有任何一處出現 A 的行動或對話 |
| A 與 NPC 私下說了一個祕密後，B 與同一個 NPC 對話（直接檢查送給假模型的請求，不經守門） | 請求裡沒有 A 的行動、對話與名稱 |
| 公開世界事件出現在 `/world` 與 `/announcements` | 文字不含觸發的玩家名稱 |
| 呼叫「附近有誰」或其他回合以外的世界讀取路徑 | `404 not_found` |
| A 送回合（未啟用限流） | `202`，有 `Location`，沒有 `RateLimit-*` |
| A 送回合（啟用限流時） | `202`，有 `Location` 與 `RateLimit-*` |
| A 的回合未結束再送一個 | `409 turn_in_progress`，`details.turn_id` 為第一個 |
| 同一個 `client_turn_id` 重送，內容相同／不同 | `200` 同一個回合、不再排一次／`409 idempotency_conflict` |
| 超過 24 小時後以同一個 `client_turn_id` 送出 | 視為新的回合，`202` |
| 原回合還在 `queued` 或 `running` 時，同一個 `client_turn_id`、同樣內容重送 | `200` 與那個回合，不是 `409 turn_in_progress` |
| 伺服器重啟後，以重啟前已提交回合的 `client_turn_id` 重送 | `200` 與那個回合 |
| 提交的回合 | 帶 `suggestions`（0～4 個，每個最多 40 字元）；提到任何其他玩家的選項被拿掉（不論他在不在 RFC-0003 §2.4 的近期名單，結果相同），回合照常提交，不計入名稱守門作廢的上限 |
| 世界存檔寫入失敗且讀不回 | 回合維持 `running` 並帶 `commit_unknown`，串流送 `commit_unknown`，取消回 `409 commit_unknown`；另一區正在執行或等世界鎖的回合作廢為 `internal`；第三區在佇列裡的回合留在佇列、不開始，世界重開後照常執行（超過排隊逾時則 `queue_timeout`）；時鐘不推進；新回合 `503 server_busy`；世界重開後依提交標記變成 `committed` 或 `voided`／`internal` |
| 紀錄為作廢、但世界持有其提交標記的回合（作廢時有串流訂閱者／沒有） | 啟動時更正為 `committed`，帶 `corrected`；以 `Last-Event-ID: 1003` 重開串流，收到 `corrected`、`narration`、`committed`；第一次開串流收到 `started`、`corrected`、`narration`、`committed`，兩種情況相同 |
| 回合通過提交檢查後，寫入超過執行逾時 | 不作廢；帶 `commit_unknown` 維持 `running`，寫完後依提交標記結束；其他區的回合照常排隊與等模型回應，它們的提交要等這個寫入結束；等到檢查期限的是 `turn_timeout`，沒有寫入 |
| 伺服器停止後只放回較舊的世界存檔與玩家檔（RFC-0003 §2.7），`<data>` 維持原樣，再啟動 | 拒絕啟動並指出玩家，不改任何紀錄；同時放回同一時間的 `<data>` 後照常啟動，已回退的 `client_turn_id` 重送不會拿到不存在的結果 |
| 回合寫入中伺服器停止，世界已寫入 | 重啟後回合是 `committed`，不是 `server_restarted`，伺服器照常啟動（回退核對在恢復之後）；用同一個 `client_turn_id` 重送拿回這個回合 |
| A 的第 3 個回合已提交（玩家檔的 `previous` 是第 2 個），停機後只放回第 2 個回合的世界存檔再啟動 | 拒絕啟動；A 的玩家檔仍是第 3 個回合之後，第 3 個回合的 NPC 記憶沒有被裁切；放回原本的世界存檔後照常啟動 |
| 備份之後 A 登出、B 的資料被刪除、C 的角色被重置，備份當下指令目錄裡還有一個未取用的公告命令；營運依程序以該備份回退後啟動 | 開始接受 `/play` 請求時，A 的舊 session 已是 `401`；B 的刪除範圍（§2.12）再次是已刪除；C 沒有角色；那個公告沒有發出 |
| 營運重置 A 的角色（A 有已提交的回合紀錄）後重啟伺服器；另一次在刪除回合紀錄之後、移除玩家層之前中斷，再執行一次 | 兩者都照常啟動；A 重置前的 `client_turn_id` 重送是新的回合 |
| 回合通過提交檢查（紀錄已記提交標記）、世界寫入之前伺服器停止 | 重啟後 `voided`／`internal`，不是 `server_restarted`；世界沒有這個回合 |
| A 的回合要成立一個 `phases` 只含夜間的旗標，進行中世界時鐘推進到白天（沒有其他回合改過世界層） | `voided`／`revalidation_failed` |
| A 的回合還在決定中、一則客服訊息還在 `pending` 時，營運刪除 A 的資料 | 回報完成之前回合已結束、訊息已是 `failed`；回報完成之後，刪除範圍內沒有任何來自它們的資料 |
| 回合在提交檢查之前伺服器停止 | 重啟後 `voided`／`server_restarted`，世界沒有這個回合 |
| A、B 同區同時送出 | 依序執行；B 先收到 `queued` 且 `position` 為 `1`，A 完成後 B 收到 `started` |
| A、B 在不同區同時送出 | 各自排隊，B 的 `position` 為 `0`；模型回應期間兩區並行，提交依序寫入 |
| 串流事件順序（訂閱時回合仍在 `queued`） | `queued`→`started`→`narration`（`segment` 遞增）→`committed`；回合已開始後才訂閱的，從 `started` 開始；全部 `narration` 相接等於 `committed.narration`；第一個 `narration` 出現時，`GET /turns/{id}` 已是 `committed` |
| 假模型輸出的整回合驗證失敗 | 串流沒有任何 `narration` 事件，直接 `voided` |
| 串流中途斷線，帶 `Last-Event-ID` 重連 | 送出回合目前狀態裡 id 更大的事件：不重複已送過的，不漏目前的狀態與結果（中間的 `queued` 位置可以略過）；重啟前後同一個事件的 id 相同，同一個 `narration` id 的內容也相同 |
| 串流回應的標頭 | 有 `Connection: close`，沒有 `Content-Length` 與 `Transfer-Encoding` |
| 用戶端停止讀取（半開連線）：緩衝區塞滿／緩衝區一直未滿 | 前者寫入逾時後、後者在串流的最長存活時間到時，伺服器關閉串流；兩種情況都釋放該玩家與全伺服器的串流名額，可以再開新的串流 |
| 輪詢 `GET /turns/{id}` 與串流的終態 | 內容相同 |
| 提交後、沒有其他狀態變更（換區、營運移區）之前 `GET /me` | `/me` 的 `state_version`、`location`、`quests`、`flags` 與 `committed.state` 完全相同（同一個形狀），`state_version` 加一 |
| 回合提交後換區，再讀那個回合 | 換區使 `state_version` 加一；那個回合的 `committed.state.state_version` 比換區後的 `/me` 小 |
| 未啟用限流，1 分鐘內連續送出多個回合（每次等前一個結束） | 全部接受，沒有 `429`；`GET /play/v1/session` 的 `limits` 為 `null` |
| 啟用限流時：1 分鐘內送第 7 個回合 | `429 rate_limited_minute`，`Retry-After` 為視窗剩餘秒數；之後視窗過去即可再送 |
| 啟用限流時：當日第 201 個回合 | `429 rate_limited_daily`，`Retry-After` 為距下次重置的秒數；重啟伺服器後仍然受限 |
| 啟用限流時：被拒絕的請求（422、409、429） | 不扣額度 |
| 啟用限流時：同一位址 1 分鐘內第 21 次帶無效的 session 請求 | 前 20 次是 `401 unauthenticated`，第 21 次是 `429 rate_limited_auth`，帶 `Retry-After` |
| 啟用限流時：作廢的回合（逾時、重新驗證失敗、`rule_violation`、`server_restarted`、`internal`、`queued` 時取消） | 退還額度；`running` 時取消成功不退還 |
| 假模型逾時 | 回合 `voided`／`turn_timeout`，佇列釋放，下一位玩家照常進行 |
| 排隊超過 `queue_timeout_seconds` | `voided`／`queue_timeout` |
| 回合進行中 B 成立一個與 A 這回合要成立的旗標互斥的世界旗標 | A 的回合 `voided`／`revalidation_failed`，A 的狀態不變 |
| B 近期在 A 所在的區域有私人事件（在 RFC-0003 §2.4 的檢查名單裡），假模型為 A 輸出的敘事提到 B 的名稱 | 整回合驗證不過，A 的回合 `voided`／`rule_violation`，串流沒有送出任何含該名稱的內容 |
| B 不在檢查名單裡（近期沒有相關的私人事件，A 的行動也沒有寫出這個詞），敘事用到與 B 同名的詞 | 不因此作廢 |
| A 在行動裡寫出 B 的名字，假模型的敘事照寫；B 在近期名單裡／不在 | 兩種情況的回應完全相同：`voided`／`rule_violation` |
| 同一位玩家一小時內第 21 次送出回合，前面已有 20 個回合因名稱守門作廢（未啟用限流） | `429 rate_limited`，帶 `Retry-After`；最早那一筆滿一小時後可以再送 |
| 取消 `queued` 的回合／決定中的 `running` 回合 | `200`，`voided`／`cancelled`／`202`，提交檢查時被拒絕，變成 `voided`／`cancelled` |
| 取消寫入中或已提交／已作廢的回合 | `409 turn_already_committed`／`409 turn_finished` |
| 同區佇列已滿再送 | `503 zone_busy`，帶 `Retry-After` |
| 伺服器重啟時有還在決定中的回合 | 該回合 `voided`／`server_restarted`，已提交的回合不變 |
| 同一位玩家開第 3 條串流 | `429 too_many_streams`（不論是否啟用限流） |
| 25 位模擬玩家各開一條串流，同時在線 | 全部正常，不觸發 `server_busy`；`/health` 仍在時限內回應 |
| 本文超過 8 KiB／`Content-Type` 不是 JSON／`action` 為空或含控制字元 | `413`／`415`／`422 invalid_action` |
| `/play` 路由內的錯誤 | 全部是 §2.9 的 JSON 物件，`request_id` 與存取紀錄那一行相同；登入兩個路徑的 `302` 轉址，以及路由之前的檢查（下一列）除外 |
| header 區塊有問題或 `Transfer-Encoding` | 維持現有的 `text/plain` 單行 `400`／`411`／`431` |
| `GET /play/v1/support/messages/{message_id}` 以自己的、別人的、不存在的 id | 自己的回 `{"message": …}`（含 `status`）；後兩者都是 `404 message_not_found`，回應相同 |
| 上一則客服訊息還在 `pending` 時再送 | `409 message_in_progress` |
| 客服訊息 | 走 `/play/v1/support/messages`；轉給客服後端的身分只有 §2.11 列出的欄位；客服讀不到別的玩家的玩家層與未公開的世界層；不進回合佇列；未設定客服時 `503 support_unavailable` |
| 玩家回合送出後立刻送客服訊息，以及連續送客服訊息 | 不受回合額度影響；預設不限；啟用限流時客服額度與回合額度各算各的 |
| 客服對話與行動原文超過 30 天；玩家層裡超過 30 天的對話歷史、規劃歷史與上一次的規劃摘要與結果（含 `previous` 裡的）；啟動時隔離的副本自隔離起超過 30 天 | 都已刪除，下一次模型請求不含它們；隔離未滿 30 天的副本仍在，即使它的原始資料已超過 30 天 |
| 玩家要求刪除資料，營運端刪除後 | 回合紀錄、客服對話、它們被隔離的副本、各區的對話歷史、規劃歷史與上一次的規劃摘要與結果（含 `previous` 裡的）已刪；NPC 記憶裡 `audience: player:<他>` 的那一組（含 `told` 原話、核心印象與那一組的 `consolidation.md`）已刪，任何記憶檔都找不到他的原話；已提交的旗標與狀態不變 |
| 登出（`POST /play/v1/auth/logout`） | `204`；cookie 與 `csrf` 立即失效，之後 `401` |
| 被移出 Discord 的玩家重新開頁（沒有 `csrf`），帶舊 session 送 `POST /play/v1/auth/logout`：`Origin` 在允許清單內／沒有 `Origin` | 前者 `204`，回應以 `Max-Age=0` 清掉 cookie；後者 `403 csrf_failed`。登出之前其他端點是 `403 not_member`；登出之後同一個 cookie 的請求是 `401` |
| 沒有角色時 `POST /turns`、`DELETE /turns/{id}`、`POST /travel` | 三者都是 `409 no_character` |
| 換區寫入玩家檔的前後停機 | 重啟後所在區域、`travel` 的去過區域、開場卡與 `state_version` 一致：都是換區前的，或都是換區後的 |
| 一區的第一個回合提交後、回合紀錄更新之前停機，重啟 | 回合恢復為 `committed`，`state` 是提交當下的（含 `state_version`），`finished_at` 是重啟後判定的時間；`/me` 的 `opening` 是 `null` |
| A 的回合紀錄檔損毀（不是 JSON），其他玩家正常，啟動 | A 的紀錄被隔離、不參與回退核對，日誌有一行（不含玩家）；伺服器啟動；A 舊的 `client_turn_id` 重送是新的回合（已提交的行動會再執行一次），`GET` 他的舊回合是 `404 turn_not_found` |
| A 的回合紀錄檔損毀，同時 B 的紀錄顯示世界存檔被單獨放回較舊的版本，啟動 | 拒絕啟動並指出 B；A 的檔案仍在原處，沒有被移到隔離目錄 |
| A 的回合被作廢為 `internal`（記有提交標記），A 接著換區；重啟時世界持有那個標記 | 回合更正為 `committed`；`state` 是提交當下的（換區之前的 `location` 與 `state_version`），不是換區後的 |
| 叫 `20` 的玩家存在時，內建客服的回覆含「20 分鐘」與「2026 年」 | 回覆 `answered`；「20」被遮蔽，「2026」不變；日誌沒有名字 |
| B 的回合觸發跨日整理、正在整理 A 那一組時，營運刪除 A 的資料；另一次刪除完成後 A 在另一區的新回合重建了同一 NPC 的那一組，B 的整理才寫回 | 刪除等正在寫那一組的整理寫完才刪，之後的整理跳過 A；後者版本不符，B 的整理丟棄、不寫回；任何記憶檔（含 `core.md`、`consolidation.md`）都沒有 A 刪除前的原話 |
| A 那一組的 `consolidation.md` 有一筆 31 天前寫入的備份 | 已刪除；事件帳裡仍在的 `told` 不受影響 |
| 已有 8 則客服回覆正在產生，第 9 位玩家送訊息 | `503 server_busy`，帶 `Retry-After`；沒有建立訊息，稍後以同一個 `client_message_id` 重送會受理 |
| 有玩家叫 `Ann`，內建客服的回覆含 `Annual`；另一則含獨立的 `Ann` | 兩則都 `answered`；前者原樣，後者的 `Ann` 被遮蔽 |
| `play.enabled` 為 `true`，分別使 `allowed_origins` 為空、缺少 Discord 祕密、`max_streams` 不小於 `max_connections`、`zone_queue_max` 為 1000 | 四者都拒絕啟動，訊息指出鍵，不含祕密的值 |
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
- **玩家可見的任務與旗標說明文字**：`/me` 的旗標只有 `id` 與 `zone`，任務只有 `title`（目前 `quests` 一律是 `[]`）；說明文字與階段另開 RFC。
- **「首殺」等需要寫出觸發玩家的紀錄**：交給相關 RFC。本 RFC 的公開世界事件預設不寫出觸發者。
- **回合以外的世界讀取端點**（例如「附近有誰」、線上名單）：留給後續 RFC。
- **多程序部署**：封測接受單一程序；需要時另行設計共享狀態。
