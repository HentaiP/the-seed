# 3D 場景橋接模組（`clients/bridge3d/`）

讓**本站自己的頁面**接上玩家 API（RFC-0004，`/play/v1/*`）：走到角色旁邊說一句話，回合由伺服器的引擎驗證並提交，頁面收到旁白與台詞、自己的狀態、可以前往的區域。

> **不要在別人寫的場景裡直接用這個模組。** 它要與 API 同源，等於把玩家的帳號交給那支程式。3D 場景放在另一個來源，由外殼頁嵌入：見 [`clients/shell/`](../shell/README.md)。

- 不依賴任何繪圖函式庫、沒有 npm 依賴、不含任何世界的名稱。也不碰 DOM；對話面板在 `clients/shell/`。
- HTTP、SSE、冪等重送、回合狀態機直接用網頁文字客戶端的模組（`../web/src/`），兩個客戶端遵守同一套規則。
- 與 API 同源；憑證是 `HttpOnly` cookie，這裡讀不到，CSRF 值只在記憶體。

## 使用

```js
import { createBridge } from '/clients/bridge3d/src/bridge.js';
import { describeError, describeProgress, describeVoid } from '/clients/bridge3d/src/messages.js';

const bridge = createBridge({ npcNames: ['老樂師', '守門人'] });   // 場景裡有身體的角色，名字與世界包相同
bridge.on('state', (s) => drawStatus(s));
bridge.on('turn-part', ({ parts }) => parts.forEach((p) => (p.kind === 'line' ? say(p.speaker, p.text) : narrate(p.text))));
bridge.on('turn-done', ({ suggestions }) => showButtons(suggestions));

await bridge.connect();                       // 不丟例外；缺什麼看 state.status
await bridge.talk('老樂師', '那支笛子是誰的？');   // 伺服器受理後 resolve；結果走事件
```

| 方法 | 說明 |
| :--- | :--- |
| `connect()` | 讀 `/session` 與 `/me`，回傳 `state`。沒登入、沒角色、連不上都不丟例外。登入或建角後、以及**每次分頁重新取得焦點時**再呼叫一次：它會核對現在是哪位玩家，並補上錯過的回合結果。進行中再呼叫，結束後會再核對一次 |
| `state` | `status`、`loginUrl`、`character`、`zone {id,label}`、`quests`（標題）、`flags`（給人看的字）、`flagsIn`（`[{id, zone}]`，要比對時用這個）、`opening`、`travel`、`suggestions`、`fight`（戰鬥中是 `{moves}`：這時能做的幾招；沒在打是 `null`）、`bag`（持有的錢與東西；世界不記帳是 `null`）、`dealt`（最近一次讀到的紀錄裡，最新的回合交出與拿到什麼，`id` 是那個回合；是這一頁說完的，或沒有成交，就是 `null`）、`consent`、`stateVersion`、`turnActive`、`npcs`、`here`（後兩個見下方「這一區的人、時段與天氣」） |
| `talk(npcName, text)` | 送出行動「我對〈名字〉說：「…」」。字裡的「」改成『』，換行折成空格 |
| `act(text, {near})` | 送出玩家自己寫的行動。`near`（選填）是當時站在旁邊的角色，會原樣出現在這個回合的事件裡，不送給伺服器 |
| `talk`、`act` 的 `staging` | 選填，`{scene, npcs: {代號: 位置代號}}`：場景裡的人現在站在哪；也可以給函式，每次送出前（含自動重送）問一次，回 `null` 就不帶。只送給 `accepts` 列了 `turn_staging` 的伺服器；伺服器中途退回舊版而回 `400` 時，重讀一次它收什麼，不收了就去掉這一欄、用原本的 id 再送一次（RFC-0004 §2.19） |
| `cancel()` | 要求取消；結果以 `turn-void` 或 `turn-done` 為準。還沒被受理的不再送，不管當時在等什麼，是 `turn-failed`、代碼 `stopped`；若伺服器其實收下了，不論從哪個回應得知，都會取消那個回合。`requested: true` 表示已經要求，或會繼續要求（一時連不上） |
| `travel(zoneId, {from})`、`canTravel(zoneId)` | 換區；只能去伺服器列出的區域。不是玩家自己按的，要帶 `from`（他現在的區）：他這時已被別的視窗帶走就不換，`zone_changed` |
| `locate()` | 重新問伺服器角色現在在哪一區（`state.zone`）；問不到回 `false`。等過一段時間再換區之前先問，別把人從別處拉回來 |
| `answerConsent(collect)` | 玩家對資料使用的回答（`true`／`false`），不替玩家選。回傳的狀態多一個 `asked`：`false` 表示伺服器已經不再詢問，沒有記錄任何回答 |
| `createCharacter(name, appearance)` | 建立角色。名稱先用 `../web/src/validate.js` 檢查；伺服器不收時丟出 `name_taken` 或 `invalid_name`；已經有角色就用那一個 |
| `logout()` | 玩家自己按的登出：這一頁不留下他的任何東西 |
| `remember(until)`、`holds(ids)` | 離開頁面去登入時用：`remember()` 是還沒有結果的提交（純資料），交給下一頁的 `createBridge({ recall })`，同一位玩家的同一代角色登入後接回。`holds` 回答同樣的字再送一次會不會算成同一次 |
| `close()` | 結束：不再送出、等待或發出任何東西。可以重複呼叫；場景在同一頁卸載時要呼叫 |

`status`：`idle`、`connecting`、`ready`、`login`、`not_member`、`no_character`、`consent`、`offline`、`closed`。只有 `ready` 能送回合與換區。`offline` 時橋接會自己重試（3、6、12、30 秒）。`no_character` 時也會自己再看有沒有角色了（5、10、20 秒，之後每 30 秒），期間 `status` 不變；頁面隱藏時不看——橋接不碰 DOM，所以由 `createBridge({ visible: () => document.visibilityState === 'visible' })` 告訴它。

| 事件 | 內容 |
| :--- | :--- |
| `state` | 狀態有變（內容同 `state`） |
| `auth` | 登入失效或不是成員；`expired` 表示原本是登入的 |
| `identity` | `{reason}`：收到就清掉私人內容（對話、泡泡、語音、還沒播的段落）。`signed_out`、`not_member`、`player_changed`：這一頁的玩家不再是同一位，草稿與輸入框也要清掉。`expired`：離頁時留下的東西過了期限，一樣全部清掉。`no_character`、`character_remade`：角色被重置了（後者是已經建好新的），同樣連草稿一起清掉。`view_changed`：伺服器說登入或角色變了，還不知道是誰；**還沒送出的字先留著**，不要自動送出。接著查到是別人時，會再來一次 `player_changed` |
| `connection` | `{online}`：斷線與重新連上，各一次 |
| `turn-…`（全部） | 都帶 `{submissionId, turnId, kind: 'talk'｜'act', npc, near, words, action, zone, resumed}`。已知時另帶伺服器回合序號 `seq`，以它而不是到達順序判斷先後。同一個 `submissionId` 就是同一次提交，接回、作廢、更正都不變；`npc` 是 `null` 表示不是對誰說的，不要猜；`zone` 是回合發生的區域，不是這個場景的就不要在這裡播 |
| `turn-start` | 回合開始；`resumed` 是接回的回合，伺服器說明它是什麼之後才會發出。若 `settled` 為真，只補記已結束的回合，不取代正在等待的回合 |
| `turn-progress` | `phase`、`position`、`startsIn`（排隊時大約還要幾秒，伺服器有說才有）、`startsLate`（過了那個時間還沒輪到）、`attempt`、`retryCode`、`connection`、`commitUnknown`、`slow`（`describeProgress` 轉成一句話）。`retryCode` 是等待重試或查詢的原因：伺服器說的 `last_turn`（自己上一個回合還在收尾）、`full`（太忙）、`maintenance`（維護），或錯誤代碼、`network`；`slow` 在開始寫之後 20 秒是 1、45 秒是 2，各發一次 |
| `turn-part` | `{parts}`：回合的段落，`{kind:'narration', text}` 或 `{kind:'line', speaker, text}`。一個回合一次，提交時才有：那之前伺服器還沒說是誰在說話 |
| `turn-done` | `parts`（全部）、`suggestions`、`state`、`corrected`、`unconfirmed`、`timing`。`unconfirmed` 是 `true` 時，有一步伺服器沒辦法確認，還沒算數：`parts` 的最後多一段給玩家看的話，照常顯示就好 |
| `turn-void` | `error`：作廢，世界沒有改變；`began` 表示曾看到這個回合開始寫作 |
| `turn-failed` | `{error, uncertain}`：未確認送成。`uncertain` 為 `true` 時，伺服器可能已經收到，再按送出只查詢、不重送（`describeFailed` 會說明）。確定未送或明確拒收才可重試，編號有效時沿用原 `client_turn_id`。`error.code` 是 `zone_changed`：玩家已經到了別的區域，所以沒有再送；`view_changed`：送出前登入或角色變了 |
| `turn-known` | `{known, uncertain}`：這些字已經算數，回合是另一個 `submissionId`（`known`），不要把字放回輸入框。`uncertain` 是 `false` 時沒有多送；`true` 時可能多送了一次，橋接層會找出來取消 |
| `turn-interrupted` | `reason: 'auth'｜'player'｜'character'｜'view'｜'lost'`：這一頁跟不下去了。`auth` 與 `view` 的回合，之後還是同一位玩家時會接回，或直接收到它的結果 |
| `announcements` | `{items, first}` |

伺服器給的文字一律當純文字顯示（`textContent`）。

### 這一區的人、時段與天氣

| `state` 的欄位 | 內容 |
| :--- | :--- |
| `npcs` | 這一區裡，已經是這位玩家故事一部分的人（名字的清單，來自 `GET /play/v1/npcs`）。不在清單裡，不代表不存在或不能搭話：能不能回應由引擎決定 |
| `here` | `{period, weather}`：這一區自己的時段與天氣 id（`/world` 的 `here`），場景照它打光；`weather` 是 `null` 表示這一區沒有天氣。伺服器說得出來時另有 `ahead`：接下來的時段與大約還要幾分鐘。`describeHere` 轉成文字，含離天黑還要多久 |

連線、回合結束、自己換區之後會讀，之後與公告一起每分鐘讀一次（連同 `/me`；`visible()` 是 `false` 時不讀）。只採用最後一次請求的回應，而且要與 `/me` 的區域相同；其他情況，以及伺服器沒有這些端點時，都是 `null`（不知道）。有變才發 `state`。

### 登入後回到場景

`createBridge({ returnTo: '〈這一頁的路徑與查詢字串〉' })`：`state.loginUrl` 會帶 `return_to`，登入後回到這一頁；沒有成功時網址多一個 `login_error`（`denied`、`not_member`、`unavailable`），這一頁說明原因之後要把它從網址拿掉，不然下一次的 `returnTo` 就對不上清單。只有伺服器的 `play.auth.return_paths` 裡有**一模一樣**的一項時才有用；沒有這一項、或舊伺服器，登入結束在文字版。

### 對話紀錄與草稿（`conversations.js`）

場景通常要記住「每個角色旁邊說過什麼、還沒送出的字」。`createConversations({names, zone})` 替場景做這件事，沒有 DOM、沒有計時器：

```js
import { GENERAL, TURN_EVENTS, createConversations } from '/clients/bridge3d/src/conversations.js';

const book = createConversations({ names: ['老樂師', '守門人'], zone: '〈這個場景的 zone_id〉' });
for (const type of TURN_EVENTS) bridge.on(type, (e) => { book.event(type, e); redraw(); });
```

| 方法 | 說明 |
| :--- | :--- |
| `draft(name)`、`write(name, {mode, text})` | 讀寫草稿；`mode` 是 `talk` 或 `act` |
| `take(name)`、`giveBack(taken)` | 送出時取走草稿；根本沒送出去就放回 |
| `event(type, e)` | 收下事件；回傳是誰的紀錄，`GENERAL` 是沒有對象的行動，`null` 是不在這個區域（不要播） |
| `next()` | 放出下一段；什麼時候放由場景決定 |
| `lines(name)`、`waiting` | 要畫的紀錄；正在等誰回應 |
| `greet(name, text)` | 場景自己的招呼，放進紀錄 |
| `unsent()` | 還沒送出的字（純資料，沒有是 `null`）；交給下一頁的 `createConversations({ kept })` |
| `confirm()`、`aside`、`owned` | 只有 `guests: true` 時要管，見下 |

沒登入也能先寫字的頁面用 `guests: true`：伺服器不再說是這位玩家時，他沒送出的字收進 `aside`（只供保存，不要顯示），這段時間寫的是訪客的；伺服器確認是同一位時呼叫 `confirm()` 放回來，換了人則由 `identity` 清掉。兩邊都有字時，新寫的留在草稿，舊的進紀錄。

## 規則

- **連線與提交。** 一次連線是一位玩家的一個 session，有自己的 CSRF 值與中止訊號；換人、登出或 `close()` 之後，它開始的請求、重試與等待全部作廢，不會用下一位玩家的身分送出。還沒有結果的提交只留給同一位玩家。每次自動重送前先讀 `/me`，玩家已經到了別的區域就不再送。
- **同一時間一個回合。** 進行中再送是 `turn_in_progress`，不會送到伺服器；另一個分頁的回合會接上。
- **不猜。** 新版伺服器在 `/session`、`/me` 給 `view`：之後每個請求與串流都帶 `X-Seed-View`，收到 `409 view_changed` 就發 `identity`、從頭開始，`player_id` 與 `character_generation` 相同時接回沒有結果的提交（兩邊都沒有世代碼時，跨登入只能比玩家）；`2xx` 少了 `X-Seed-View-Checked`（有東西把標頭拿掉）時不採用，之後每次讀取前後都重讀 `/session`，兩次的 `view` 都等於這條連線綁定的那一個才採用，主控台會有一行警告。沒有 `view` 的伺服器，回合清單要在前後兩次核對都是同一次登入時才採用。**需要伺服器在回合裡回傳 `client_turn_id`**：沒收到回答的提交靠它認出來、取消，也靠它不重複執行。不回傳時不從文字猜是哪個回合，所以取消可能沒有送出。
- **CSRF 過期**（同一位玩家在別的分頁重新登入）：送回合、換區、取消與資料使用的回答都會重讀 session、再送一次；換了人就不送。
- **不重複送出。** 一句話和它的回合只有一份記錄（`../web/src/sends.js`），兩個客戶端共用。每個回應都先交給它：先說結束的算數，晚到的舊內容不算；玩家取消過的，不論從哪個回應得知有這個回合，都由它送 `DELETE`，直到伺服器說結束。伺服器明確拒收且允許重試時，才會以原編號自動重送。沒收到回答時只查詢紀錄，不靠同文認定送達，也不因編號過期就當成新行動。正在取消或因伺服器問題作廢的回合，結果未定前也不重送。串流斷了帶 `Last-Event-ID` 接回，好好結束卻沒有結果時先讀那個回合，再不行改輪詢；重新整理靠 `/me.active_turn` 接回。
- **旁白與台詞**：誰在說話只看伺服器給的 `passages`。是 `null`，或舊伺服器沒有這個欄位時，整段文字當一段旁白（結尾的建議行動段落除外），不從文字猜：旁白也可能寫出 `名字：「…」`。這時台詞照樣讀得到，只是沒有泡泡與語音。
- **進度**：只有伺服器給的任務標題與旗標 id；`opening.quests` 是那一區有哪些任務，不是玩家的進度。

## 在本機試

`dev/serve.py` 開兩個站：本站（文字版、外殼頁、`/play`）與場景站，名字與埠號都不同，所以測得到真的邊界。

```bash
# 假伺服器；/docs/ 是放場景的靜態網站，只在場景站提供
python3 clients/bridge3d/dev/serve.py --docs 〈靜態網站目錄〉 --scenes 〈scenes.json〉 --speaking --zone 〈zone_id〉=〈名稱〉

# 真的 seed-server（腳本模型、假的登入頁；不用任何金鑰）
python3 clients/bridge3d/dev/scripted_server.py --checkout 〈有 play API 的 checkout〉 --pack 〈世界包〉 --data 〈資料目錄〉 --origin http://127.0.0.1:8790
python3 clients/bridge3d/dev/serve.py --docs 〈靜態網站目錄〉 --scenes 〈scenes.json〉 --play http://127.0.0.1:8791
```

先在 `http://127.0.0.1:8790/`（文字版）登入、建立角色，再開 `/clients/shell/?scene=〈場景〉`；清單的格式見 [`clients/shell/`](../shell/README.md)。`scripted_server.py` 需要 PyYAML 與 markdown-it-py（`pip install pyyaml "markdown-it-py>=4.3,<5"`）。兩個站都只回應以 `127.0.0.1` 或 `localhost` 加它的埠號為名的請求，`/play` 只收自己頁面的 `Origin`；其他名字（例如指到 127.0.0.1 的外部網域）一律拒絕。

`--return-path 〈路徑〉`（兩支都有，可重複）：登入可以結束在這一頁，用來試 `signInHere`。

`--csp scene`、`--three 〈解開的 three 套件〉`、`--rewrite` 用來試場景部署時的 CSP：`script-src 'self'` 會擋掉行內 import map，所以 `--rewrite` 把裸的 `three` import 改寫成路徑（只動 `import`，別的字串與註解不動），並放進框裡用的暫時儲存；部署工具讀不成的程式，這裡也回 500，寫明哪一行。場景站一律送 `Access-Control-Allow-Origin: *`，所以全部放在一段每次啟動都不同的隨機路徑下面。

## 測試

```bash
node --test clients/bridge3d/tests/*.test.js                  # 預設是新的伺服器；舊伺服器的情況逐一寫明
python3 clients/bridge3d/dev/test_serve.py
```
