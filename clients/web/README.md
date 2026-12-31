# 網頁文字客戶端（`clients/web/`）

玩家用的文字版網頁客戶端，對應 RFC-0004 玩家 API（`rfcs/0004-play-api.md`，`/play/v1/*`）。純靜態：HTML＋CSS＋原生 JS module，不用打包工具、沒有 npm 依賴、不載入任何外部資源（CDN、字型、追蹤）。不綁定任何世界包；畫面上的世界資訊全部來自 API。

## 功能

| 畫面／流程 | 對應 API |
| :--- | :--- |
| 登入：「以 Discord 登入」是一般連結，指向 `/play/v1/auth/login`；回來時顯示 `login_error` 的四種原因（`denied`、`state_invalid`、`not_member`、`unavailable`），並從網址列移除該參數 | §2.3 |
| 首次建角：名稱 2～24 字（漢字、假名、拉丁字母、數字與 `々 〆 ー ｰ` 等；名字中間可用單一空格、`·`、`・`、`-`；不可 emoji 或其他符號，看不見的字元如 U+FEFF 以 `U+XXXX` 指出），即時檢查並顯示字數；伺服器回的 `name_taken`、`invalid_name`（`format`／`reserved`）顯示在欄位下方；Discord 暱稱合規時預先填入。規則與 seed-server 相同（見下方「角色名規則」）。建立後直接進入遊戲並顯示「角色已建立」：建立角色會換掉 `view`，新的值在 `201` 裡；沒有的話重讀 `/session` | §2.4、§2.17 |
| 行動輸入：Enter 送出、Shift＋Enter 換行（輸入法組字中不送出）；1～500 字、最多 5 行 | §2.5 |
| 排隊進度：「前面還有 N 個行動。」→「等待回覆……」（開始寫之後 20 秒換成「還在寫回覆……」，45 秒換成「這次比較久，還在寫。」）→ 逐段敘事 → 「回合完成。」 | §2.5、§2.7 |
| 提交狀態未知：串流的 `commit_unknown` 事件或回合物件的 `commit_unknown` 欄位 → 回合仍是進行中（不能送下一個、不提供取消），狀態列以警示色寫「已送達，正在核對結果。請勿重送。」；伺服器重開世界後照 `committed`／`voided`（`internal`）結束。絕不顯示成完成 | §2.5、§2.7 |
| 世界暫停與重開：`503 world_paused`（營運暫停）說明暫時不能行動或換區；`503 server_busy` 照伺服器給的 `details.reason` 說明（`last_turn` 上一句還在收尾、`full` 忙碌、`maintenance` 維護中；沒有或不認得就只說忙碌），送回合時會自動重送；`delete_incomplete` 也有中文提示 | §2.9 |
| SSE 逐段敘事：以 `fetch` 讀串流；斷線帶 `Last-Event-ID` 重連，事件 id 去重；串流正常結束卻沒有最後的事件時，先讀 `GET /turns/{id}`，用它換掉已收的片段；10 秒沒有開起來，或 20 秒沒有任何資料（伺服器每 15 秒 ping）就視為斷線、寫「重新連線中……」，先讀一次那個回合再重連；串流數超限（`429 too_many_streams`）、`503` 或連續失敗時改為每 2.5 秒輪詢 `GET /turns/{id}`；輪詢也失敗時越隔越久（5 秒起、最多 30 秒），並遵守 `Retry-After` | §2.7 |
| 重新整理頁面：`/me` 的 `active_turn` 有值時自動接回該回合 | §2.4 |
| `client_turn_id` 冪等重送：沒收到回應、非 JSON 錯誤（代理）、`500 internal`、`503 server_busy`／`zone_busy` 時，以**同一個 id、同樣內容**自動重送（指數退避、遵守 `Retry-After`；沒收到回應的最多 5 次，`503` 是確定沒有受理，所以會一直試），期間可以按「取消這個回合」停止。從按下送出算起超過 2 分鐘就不再自己送，照實際經過的時間算：手機收起來太久，醒來時不會送出，字回到輸入框並寫「等待逾時，已停止重送。」；放棄後按「重試送出」、或中間送過別的行動再送同一句，都沿用同一個 id，所以伺服器不會多算一個回合。伺服器可能已經收到時，那一筆寫「送達未確認」，並馬上去回合清單找：找到就接回來。只有伺服器比對過編號才給的拒絕（§2.5「什麼時候知道沒有這個回合」）能消掉「不確定」，一般的 `503` 不行。每次自動重送前先讀 `/me`：玩家已經到了別的區域就不再送，保留文字。伺服器只比對 24 小時內的編號：首次送出滿 23 小時或時間不明時，若結果未明就先查最近 20 筆；查不到就不送，提醒可能已生效，由玩家決定要不要當成新的一句再送。若已明確拒絕，則只在玩家重新按送出時換新 id | §2.5 |
| 回合作廢：顯示原因（八種作廢代碼，含伺服器錯誤 `internal`），附「重新送出這個行動」按鈕把原文放回輸入框 | §2.5 |
| 回合更正：伺服器曾把一個回合記為作廢、但世界其實已寫入時會更正為已提交——`GET /turns/{id}`／`GET /turns` 的回合物件帶 `corrected: {code, message}`，串流在 `voided`（1003）之後送 `corrected` 事件（1004），敘事從 1005 起。收到就把畫面上的作廢改成已提交、顯示敘事（並標一句「這個回合先前顯示為作廢……現在改為已提交」）。作廢原因是 `internal` 或 `server_restarted` 時，會在 5、20、60 秒後各重新讀一次該回合（最多三次），一更正就更新畫面 | §2.5、§2.7 |
| 取消：排隊或執行中可按「取消這個回合」（`DELETE /turns/{id}`）。取消之後通常可以馬上再送。從按下送出那一刻起就可以取消，不管當時在等什麼（核對上一次的結果、讀玩家在哪、重讀 session、等下一次重送）：立刻停止，不再送，字回到輸入框。正在路上的那一次最多再等 3 秒；它若被受理，不論從哪個回應得知，都取消那個回合。取消的意思跟著那一句，直到伺服器說它結束：`DELETE` 沒有回應就再送，同一位玩家重新登入後也接著送。還沒有結果時又送同一句，會先等它：做完了就不再送，作廢了才送。先前有一次沒收到回應時，不寫「已取消」，寫「已停止重送。」與「不確定是否送達」 | §2.5 |
| 一個回合只有一個結局：送出、取消、單筆查詢、清單、串流，哪個回應先說它結束就採用，輸入列馬上放開；之後晚到的舊內容不會把它改回進行中。唯一的例外是伺服器更正（作廢改成已提交） | §2.5、§2.7 |
| 每個請求都有期限（讀取 10 秒，寫入 20 秒），到了就當作沒有回應往下走 | — |
| 狀態面板：角色（名稱與外觀）、所在地、任務標題（有任務時才顯示）；旗標 id 與狀態版本不列出；回合提交後更新 | §2.4 |
| 建議行動：輸入框上方的按鈕，來源是回合的 `suggestions`（SSE `committed`、`GET /turns/{id}`、`GET /turns`）或 `/me.opening.suggestions`（有開場時優先）。點了只把文字填入輸入框，不送出；蓋掉自己打的草稿時可按「還原原本輸入的內容」；回合進行中隱藏，作廢的回合不換掉建議；自由輸入永遠可用 | §2.5 |
| 開場卡：`/me.opening` 不是 null 時，敘事區最上方顯示區域名、簡介、任務標題（可收合）；該區第一個**已提交**的回合之後才消失（送出時、進行中或作廢時仍顯示）。它在的時候，每 60 秒重讀一次 `/me`：世界事件開始、換階段或結束，任務與建議跟著換 | §2.4 |
| 換區：`/me.travel` 存在時，狀態面板列出 `destinations`（標示「去過」／「新區域」／「直達」；直達在確認時說明不算爬塔進度），按下後確認，再 `POST /play/v1/travel`；成功時以回應的 `/me` 更新畫面（窄螢幕會收起面板）；回合進行中停用。`409 turn_in_progress`（同時接上那個回合）、`422 invalid_destination`（重新讀 `/me` 更新清單）、其他錯誤（網路、5xx…）各有提示 | §2.4 |
| 客服對話框的說明多一句「不知道要做什麼時，可以問我。」 | §2.11 |
| 敘事：回合有 `passages` 時照它顯示（旁白照原樣，台詞是 `名字：「…」`，不認得的種類當旁白）；是 `null` 或沒有這個欄位（舊伺服器）時顯示 `narration` 全文，可能包含結尾的建議行動段落 | §2.15 |
| 回合紀錄：載入最近 20 回合，捲到頂端（或按「載入更早的回合」）以伺服器給的 `next` 當 `before` 往前載入（`next: null` 就是沒有更早的），保持捲動位置 | §2.5 |
| 世界：上方列顯示世界 id、日數與時段、天氣；`/world` 有 `here` 時，時段與天氣用玩家所在區域的（所在區域與 `/me` 不同時先重讀 `/me`），沒有時用 `world` 的；天氣 id 是常見名稱時顯示中文（晴、多雲、陰、雨、雪、霧、暴風等），「時段_天氣」如 `evening_cloud` 拆成「傍晚，多雲」，不認得的 id 原樣顯示；`here` 有 `ahead` 時顯示離天黑（夜裡是離天亮）大約還要多久；世界公告列在面板，每 60 秒以游標補新的（分頁隱藏時暫停） | §2.10 |
| 客服：上方列「客服」開對話框；`/session` 的 `support.available` 為 false 時上方列改顯示「客服目前沒有開放」並停用入口，`support.display_name` 是 agent 的顯示名（沒有時用「客服」）；訊息以 `client_message_id` 冪等送出，回覆以 SSE（`reply`／`done`／`failed`）逐段顯示，串流接不回時改以 `GET /support/messages/{message_id}` 輪詢那一則（訊息不存在或已過期是 `404 message_not_found`，顯示「找不到這則客服訊息」）；一次一則：`409 message_in_progress` 時保留輸入、說明「上一則訊息還在等回覆」並接上那則等待中的訊息（打開對話框時也會接上）；`503 support_unavailable` 顯示「客服目前沒有開放」 | §2.11 |
| 資料蒐集同意（伺服器開了 `play.consent` 才有）：`/me.consent.state` 是 `unanswered`（沒回答過，或回答的是舊版說明）時，建角之後、進入遊戲畫面之前先開對話框：伺服器給的問句、可捲動的隱私說明，「同意」「不同意」兩顆按鈕樣式相同、都不預選也不預先聚焦（焦點在說明上），按 Enter 不會替玩家選；不回答關不掉（Esc 無效），但對話框裡可以登出。選了就 `PUT /play/v1/me/consent`（`{"collect": true\|false}`，帶 CSRF；`session.accepts` 列出 `consent_version` 時另帶玩家讀到的 `version`，說明已經更新就是 `409 consent_changed`，重新讀過再問，這時一定要回答），成功後用回應的 `/me` 繼續。關窗重開後可改選，寫入按點選順序排隊；關窗後儲存失敗也會顯示通知。建角畫面上，支援 `consent_version` 的伺服器也可從「資料使用」選不同意來撤回，不必先建角。遊玩時上方列的「資料使用」可隨時重看說明、看目前的選擇並改變（撤回就是改選不同意）。玩的途中說明改版（伺服器回的 `/me` 又變成 `unanswered`）時同樣先問。伺服器回 `404 not_found`（不再詢問）時直接關閉。`/me` 沒有 `consent` 時什麼都不顯示 | §2.18 |
| 登出：`POST /play/v1/auth/logout`，清掉記憶體中的 CSRF 與所有畫面狀態 | §2.3 |
| 401／`403 not_member`：任何請求遇到都中止等待中的重試與串流、清掉畫面與輸入框，整頁重新載入到登入畫面並說明原因 | §2.9 |
| 別的分頁重新登入或換了帳號：回到這個分頁時、以及寫入請求得到 `csrf_failed` 時，重讀 `/session`。是哪一位玩家看 `player_id`：同一位就換上新的 CSRF 值（該請求只重送一次），畫面與正在打的字都不動；換了人就清掉所有內容與輸入框、整頁重新載入。核對途中又回到分頁會再核對一次；核對完成前不送出寫入請求。核對時才知道登入已失效或不再是成員，就照那個處理，不說成連線問題。回合清單與客服紀錄沒有寫是誰的，所以讀完再核對一次 session，前後是同一次登入才採用。新版伺服器在 `/session` 與 `/me` 給 `view` 時，之後每個請求與串流都帶 `X-Seed-View`，不必再前後核對。回到分頁時 `focus` 與 `visibilitychange` 合成一次 | §2.3 |
| 標頭被拿掉：帶了 `X-Seed-View` 的 `2xx` 沒有 `X-Seed-View-Checked: 1`，表示中間有東西拿掉標頭。不採用那個回應；這一頁之後不再帶 `view`，每次讀取前後各讀一次 `/session`，兩次的 `view` 都要等於這一頁綁定的那一個才採用（不是只比兩次彼此相同），不同就清掉畫面重新開始，主控台記一行警告。不是 `2xx` 而少了標頭時只看狀態碼與錯誤代碼，不採用 `details` 與限流；被別的回合擋住時改讀 `/me` 找出是哪一個。寫入回了 `2xx` 就是已經生效：不重送，只重新讀取狀態；連狀態都讀不到時說明「已送達，暫時查不到結果」，再按一次會沿用同一個 id | §2.17 |
| 角色被重置：玩過之後任何請求回 `no_character`，就清掉舊角色的畫面、紀錄與還沒送出的字，整頁重新載入 | §2.17 |
| `view` 變了（`409 view_changed`，或重讀 `/session` 發現不同）：中止在途的請求，清掉伺服器給的所有內容，先收起草稿，再重讀 `/session`。`player_id` 與 `character_generation` 相同（同一角色重新登入；舊伺服器沒有世代碼時只比玩家）：在原頁重新載入內容，**還沒送出的字都留著，不會自動送出**——行動、客服與建角的輸入框恢復；正在送出的那一句回到輸入框（框裡已有別的字就留在紀錄裡，附「重試送出」），沿用原本的 `client_turn_id`，再送也不會多一個回合。玩家剛按的動作因此沒有執行時會說明。換了人、換了角色或已經登出：連同輸入框全部清掉、整頁重新載入 | §2.17 |
| 接回回合時先讀到它的行動才開串流（串流不含行動），暫時讀不到就重試。`client_turn_id` 就是剛才沒收到回答的那一次時，撤掉失敗的那一筆並清掉輸入框裡的同一句。**需要伺服器在回合裡回傳 `client_turn_id`**：不回傳時不從文字猜，兩筆都留著，取消也可能沒有送出 | §2.5 |

介面：深色預設（上方「◐」切換淺色，選擇存在 `localStorage` 的 `seed.theme`，這是唯一存的東西）；寬螢幕右側是狀態與公告面板，窄螢幕（< 900px）收成從下方展開的面板；鍵盤可完成所有操作，有「跳到行動輸入」連結；敘事以 `aria-live="polite"` 逐段朗讀，排隊狀態是 `role="status"`。

## 檔案

```text
clients/web/
├── index.html            # 頁面骨架；所有文字以 data-i18n 從 strings.js 填入
├── styles.css            # 深色／淺色主題、RWD
├── package.json          # 只宣告 "type": "module"（讓 node --test / --check 把 .js 當 ES module），沒有依賴
├── src/
│   ├── strings.js        # 所有介面字串（繁中）；翻譯只要改這個檔
│   ├── app.js            # 畫面與流程（唯一碰 DOM 的地方，另有 dom.js）
│   ├── dom.js            # 建立元素的小工具：字串一律成為文字節點，不用 innerHTML
│   ├── api.js            # /play/v1 呼叫、CSRF（只在記憶體）、§2.9 錯誤物件
│   ├── sse.js            # SSE 解析器（WHATWG 規則，可分段餵入）與讀取 fetch 回應
│   ├── session.js        # 重讀 /session，比對還是不是同一位玩家、同一個 view
│   ├── sends.js          # 一句話與它的回合，從按下送出到結束：編號、重送、取消、新舊回應誰算數（兩個客戶端共用）
│   ├── turns.js          # 串流跟隨（重連、去重、改輪詢）、閒置偵測、哪些拒絕可以再送
│   ├── turn-state.js     # 回合狀態機（純函式 reducer）
│   ├── guidance.js       # 建議行動、開場、換區、段落（passages）的讀取與清理（全部是選用欄位）
│   ├── consent.js        # /me.consent 的讀取（選用欄位）與 PUT 的本文
│   ├── validate.js       # 角色名、外觀、行動、客服訊息的檢查
│   └── util.js           # UUID v4、可中止的 sleep
├── tests/                # node --test（不需安裝任何東西）；mini-dom.js 與 play-api.js 是測試用的小型 DOM 與記憶體裡的 API；name-cases.json 是與伺服器共用的角色名案例
└── dev/
    ├── fake_play_server.py       # 本機假 /play 伺服器（Python 標準函式庫）
    └── test_fake_play_server.py  # 用 http.client 從頭到尾驗證假伺服器
```

## 在本機試玩

需要 Python 3.11 以上，不用安裝任何套件：

```bash
python3 clients/web/dev/fake_play_server.py
# fake /play server: open http://127.0.0.1:8780/
```

用瀏覽器開 `http://127.0.0.1:8780/`：

1. 按「以 Discord 登入」，會到假的授權頁。選「Aria（玩家 A）」或「阿樹（玩家 B）」登入；也可以選拒絕、非成員、state 不符、Discord 沒有回應，看四種 `login_error` 的畫面。用兩個瀏覽器（或一般＋無痕視窗）可同時登入兩位玩家。
2. 建立角色。`老樂師`、`守門人`、`Mira` 是假世界的 NPC 名稱（保留字），`GM`、`Admin`、`System` 是內建保留字。建立後先看到起始區的開場卡與建議按鈕；狀態面板有「換區」。示範區域依序是 `zone-001` 起始廣場、`zone-002` 北門外的小徑、`zone-003`（未開放，換區會跳過）、`zone-004` 霧中的高塔：一開始只能去下一個開放區域，去過的區域之後都能回去；回合進行中不能移動。
3. 送出行動（可先點建議按鈕）。每個新回合前面先有 2 個假的回合，看得到排隊進度。行動裡的字可以控制結果：

| 行動含有 | 結果 |
| :--- | :--- |
| `作廢`／`void` | 作廢，`rule_violation` |
| `逾時`／`timeout` | 作廢，`turn_timeout` |
| `重啟`／`restart` | 作廢，`server_restarted` |
| `忙碌`／`busy` | 作廢，`model_unavailable` |
| `斷線`／`drop` | 第一段敘事之後切斷串流一次（看客戶端接回） |
| `打聽`／`ask` | 得到一個個人旗標 |
| `無建議`／`nosuggest` | 回合沒有建議（`suggestions: []`） |
| `標記`／`markup` | 建議裡多一個含 HTML 標記的字串（看它以純文字顯示） |
| `未知`／`unknown` | 回合進入提交狀態未知約 4 秒（期間其他玩家的新回合、換區、建角色回 `503 server_busy`），之後提交 |
| `未知失敗`／`unknown`＋`fail` | 同上，之後作廢（`internal`） |
| `很慢`／`slow` | 寫 50 秒才提交（看「還在寫回覆……」） |
| `更正`／`correct` | 同上進入提交狀態未知，之後先作廢（`internal`，世界其實已寫入），約 3 秒後世界重開並更正為已提交（`corrected`；串流續接 1003 之後送 `corrected` 1004、敘事從 1005 起） |

客服問「不知道要做什麼」會回目前區域的建議；訊息含「失敗」時客服不回覆（`failed`）。客服一次一則：前一則還在等回覆時再送會得到 `409 message_in_progress`。

營運狀態可以用本機開發用的控制端點切換（不需登入，只有這個假伺服器有；要加 `--dev-controls` 才會開啟，否則路徑是 404）：

```bash
curl -X POST -H 'Content-Type: application/json' -d '{"paused": true}' http://127.0.0.1:8780/__dev/world      # 營運暫停 → 503 world_paused
curl -X POST -H 'Content-Type: application/json' -d '{"reopening": true}' http://127.0.0.1:8780/__dev/world   # 世界重開中 → 503 server_busy
curl -X POST -H 'Content-Type: application/json' -d '{"paused": false, "reopening": false}' http://127.0.0.1:8780/__dev/world
curl -X POST -H 'Content-Type: application/json' -d '{"consent_version": 2}' http://127.0.0.1:8780/__dev/world      # 同意說明改版（要 --consent）→ 重新詢問
```

選項：`--port`、`--speed 0.3`（所有延遲乘上這個倍數）、`--queue 0`（不要假的排隊）、`--no-support`（客服回 503）、`--rate-limits`（帶 `RateLimit-*` 標頭、每分鐘 6 回合）、`--dev-controls`（開啟 `POST /__dev/world`）、`--linger 〈秒〉`（取消之後，上一句的模型呼叫還要這麼久才結束，期間再送是 `503`）、`--consent`（詢問資料蒐集同意：`/me.consent` 與 `PUT /play/v1/me/consent`，同 seed-server 的 `play.consent`）、`--return-path 〈路徑〉`（可重複；登入可以結束在這一頁，同 `play.auth.return_paths`）、`--quiet`。假伺服器只綁 `127.0.0.1`、資料只在記憶體、關掉就消失。它不是正式伺服器：沒有真的 OAuth，cookie 名稱是 `seed_play_dev` 且不帶 `Secure`（因為是 http），其他行為照 RFC。

## 測試

```bash
node --test clients/web/tests/*.test.js            # 純邏輯，以及真正的頁面（app.js＋index.html）在小型 DOM 與記憶體 API 上的流程
for f in clients/web/src/*.js; do node --check "$f"; done
python3 clients/web/dev/test_fake_play_server.py   # 假伺服器從登入到登出的端到端測試
```

需要 Node 20 以上（CI 用 20）。`tests/static.test.js` 另外檢查：介面用到的字串鍵都存在、程式碼沒有 `innerHTML` 一類的 HTML 解析、`index.html` 沒有 inline script／style／事件屬性、沒有外部網址、`localStorage` 只存主題、沒有寫死特定世界的名稱、只呼叫 `/play/v1`。

## 部署

- 與 API **同源**：由反向代理提供這個目錄的靜態檔，並把 `/play/` 轉給 seed-server。客戶端只打 `/play/v1/*`，不需要 CORS。
- seed-server 的 `play.auth.post_login_path` 設成這個頁面的路徑（例如 `/`）；`allowed_origins` 只放這個網站的來源。
- 建議反向代理對靜態檔送出與 `index.html` 內 `<meta>` 相同的 CSP，另加 `frame-ancestors 'none'`（meta 不支援這一項）：

  ```text
  Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'
  Referrer-Policy: no-referrer
  X-Content-Type-Options: nosniff
  ```

- 靜態檔都要送 `Cache-Control: no-cache`：不然更新之後，瀏覽器可能拿舊的模組配新的，整頁不會動。用 `clients/shell/tools/deploy_files.py shell` 打包時，程式與樣式在 `/v/〈編號〉/`，只剩頁面需要這個標頭（見 `clients/shell/README.md`「部署」）。
- `.js` 要以 `text/javascript` 送出（ES module 的要求）。
- 同一個網站有 3D 場景的外殼頁（`clients/shell/`）時，這裡會讀 `/clients/shell/scenes.json`：玩家在某個場景的區域，上方就有「3D 場景」的連結。沒有那個檔案就沒有連結。這裡只用區域與名稱，場景的作者（`author`）寫在外殼頁。網址加 `#travel` 會直接打開「換區」。
- 不用部署 `tests/`、`dev/`、`package.json`。

## 安全

- 敘事、玩家輸入、公告、客服回覆一律以文字節點插入（`dom.js`），不經 HTML 解析。
- 沒有 inline script 或 style，相容嚴格 CSP。
- 不在 `localStorage`／`sessionStorage` 存任何憑證。session 是伺服器設的 `HttpOnly` cookie，頁面讀不到；CSRF 值只在記憶體裡，重新整理後從 `GET /session` 重拿。

## 翻譯

所有字串在 `src/strings.js` 的 `STRINGS`。複製一份、翻譯值、保留鍵名，並改 `LOCALE` 與 `index.html` 的 `lang`。`{name}` 是佔位字，由 `t()` 填入。唯一不在這個檔的字串是 `index.html` 的 `<noscript>` 提示（沒有 JS 時無法替換）。

## 角色名規則

與 seed-server 的 `play_names.py` 相同：NFC 正規化、去掉頭尾空白（照 Python `str.strip()` 的空白定義，所以 U+FEFF 不會被去掉）後 2～24 字；每個字都要在一張**固定的碼位範圍表**裡（`src/validate.js` 的 `NAME_LETTER_RANGES`，與伺服器的 `_LETTER_RANGES` 逐段相同）：漢字（基本區、擴充 A～I、相容區與補充）、平假名、片假名（含語音擴充）、半形片假名、拉丁字母（基本、Latin-1 字母、擴充 A／B／Additional、全形）、ASCII 與全形數字，加上 `々 〆 ー ｰ ゝ ゞ ヽ ヾ ﾞ ﾟ`。單一空格、`·`、`・`、`-` 只能夾在兩個字之間；`ﾞ`、`ﾟ` 只能緊接在能加它的半形片假名後面，合起來算一個字；`Ŀ`、`ŀ` 後面視同已經有一個分隔符（比對時是 `l·`）。比對是否同名用 NFKC → casefold → 去掉剩餘的結合音標。

不在表裡的一律拒絕，例如 Latin 修飾字母 `ʰ`、序數指示 `ª º`、下標字母 `ₐ`、`µ × ÷`、半形中點 `･`、`〇`、變體假名、其他文字系統，以及任何位置的 U+FEFF。判斷只查這張表，不問執行環境的 Unicode 資料庫，所以任何瀏覽器、Node 或 Python 版本結果都一樣。

`tests/name-cases.json` 與伺服器的 `server/seed-server/tests/name-cases.json` 逐位元組相同（伺服器那份是來源；伺服器改了就整份複製過來）。客戶端測試與假伺服器測試都讀它。另外在 repo 外對每一個碼位比對過客戶端與伺服器（Node 20／26 × Python 3.11／3.14，單字與多種完整名稱）：0 差異。

## 回應形狀（對照 seed-server 的實作）

RFC-0004 沒有給下列回應的完整 JSON；客戶端照 seed-server（`server/seed-server`，`/play` 實作）的實際回應處理，並對真的伺服器做過端到端操作。假伺服器也回同樣的形狀：

| 回應 | 形狀 |
| :--- | :--- |
| `GET /session` | `{"session": {"view", "player_id", "display_name", "csrf", "has_character", "limits"}}`（客戶端不用 `has_character` 與 `limits`；有沒有角色以 `GET /me` 的 `404 no_character` 判斷） |
| `GET /turns` | `{"items": [回合物件…], "next": <下一頁的 before 或 null>}`，新到舊；回合物件同 `GET /turns/{id}`。沒有 `next` 的伺服器以最小的 `seq` 推算 |
| `POST /character` | `201`：`{"character": {…}, "view"}`；`view` 是建立之後的值 |
| 回合物件 | `id`、`client_turn_id`、`seq`、`status`、`position` 與選填的 `starts_in` 或 `starts_late`（排隊時）、`commit_unknown`（執行中且提交狀態未知時：`{code, message}`）、`action`、`narration`／`passages`／`state`／`suggestions`（提交後）、`corrected`（曾作廢而更正為提交時：`{code: "corrected", message}`）、`error`（作廢後）、`created_at`、`finished_at` |
| 回合串流的事件 id | `queued` 從 1 起，位置或等待時間每改變一次加一（假伺服器用 1000 − 位置）、`started` 1001、`commit_unknown` 1002、`voided` 1003、`narration` 自 1003 起、`committed` 接在最後一段之後；更正為提交的回合（不曾或曾經送出 `voided`）另有 `corrected` 1004，`narration` 自 1005 起；第一次連線只給目前狀態 |
| `DELETE /turns/{id}` | 排隊中 `200`（已作廢）、執行中 `202`（結果以串流的 `voided` 為準）；提交狀態未知時 `409 commit_unknown` |
| `GET /support/messages` | `{"items": [{"id", "at", "text", "status": "pending"｜"answered"｜"failed", "reply", "error"}], "next"}`，一則物件包含玩家的訊息與客服的回覆 |
| 客服串流 `done` | `data` 帶 `text`（回覆全文）；沒有就以 `reply` 段落相接為準 |
| `POST /travel` 成功 | `{"me": {…}}`（與 `GET /me` 相同）；也接受直接回 `/me` 物件本身。沒有角色是 `409 no_character` |
| `GET /announcements` | `{"items": [{"id", "at", "kind", "text"}], "next": "c_<n>"}`，舊到新 |

`/play` v1 的追加欄位（回合的 `suggestions`、`/me.opening`、`/me.travel`）、`POST /travel`、`GET /support/messages/{message_id}` 與錯誤碼（`commit_unknown`、`message_in_progress`、`invalid_destination`、`message_not_found`）已寫進修訂後的 RFC-0004（仍是 Draft）。客戶端把追加欄位都當選用：伺服器沒有這些欄位時，建議列、開場卡、換區區塊都不出現。

RFC-0004 §2.15～§2.17 與 `return_to`、`here` 是後來加的：`view` 與 `X-Seed-View`、`client_turn_id`、`passages`、`here`、`return_to`、`/npcs`（文字客戶端不用最後兩樣）。除了 `client_turn_id`（取消與不重複執行都靠它），這些都是選用的，連到沒有它們的伺服器時照上表的舊規則。
