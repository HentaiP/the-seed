# 3D 場景的外殼頁（`clients/shell/`）

玩家在 `/clients/shell/?scene=〈場景〉` 開一個 3D 場景。場景是別人寫的程式，放在**另一個網站**，跑在沒有自己來源的沙箱 iframe 裡；登入、對話、伺服器的每一個字、語音、公告與資料使用的詢問，都在外殼這一頁。

目的只有一個：**場景的程式拿不到登入、CSRF 與任何伺服器文字，也不能替玩家做任何事。** 場景整個被換成惡意程式時，最壞只能亂畫自己的畫面、謊報玩家走到誰旁邊、把自己弄壞。

場景佔滿整個視窗，外殼的東西疊在上面，一次只有一樣：

| 看到 | 什麼時候 |
| :--- | :--- |
| **進門** | 一開始。場景在後面載入；登入，或先逛逛。缺角色、資料使用、不在這一區，都在這裡一件一件補 |
| **走路** | 只有場景、右上角的選單鈕，站在人旁邊時下面多一顆「跟〈名字〉說話」 |
| **對話** | 畫面下半的字：開口 → 等待 → 讀回答（分頁、逐字）→ 開口。沒登入也能先打字，送出時才問 |
| **回看、選單** | 蓋在上面，Esc 一次退一層 |

外殼的東西開著時 iframe 是 `inert`，場景收不到按鍵，也關不掉它。玩家隨時可以離開對話；問題不會取消，回答會等他回來聽。

## 檔案

| 檔案 | 內容 |
| :--- | :--- |
| `src/main.js` | 入口：先看頁面、樣式與程式是不是同一版，不是就重新載入（五分鐘內最多兩次），再不行給文字版的出口 |
| `src/start.js`、`src/shell.js` | 外殼頁：把下面幾樣接起來 |
| `src/delivery.js` | 玩家的話後來怎麼了：對話、紀錄、提示都用這裡的說法 |
| `src/door.js`、`src/consent.js` | 進門與登入後的步驟；資料使用的詢問 |
| `src/sign-in.js`、`signed-in.html` | 登入在另一個視窗進行，結束在這一頁（程式是 `src/signed-in.js`） |
| `src/talk.js`、`src/pages.js` | 一段對話；回答的分頁與逐字 |
| `src/player.js`、`src/kept.js` | 誰在玩、還缺什麼、離開頁面時留下什麼 |
| `src/keyboard.js` | 鍵盤在誰手上，見下方 |
| `src/scenes.js`、`scenes.example.json` | 場景清單：營運者寫的，場景給的名稱一律不採用 |
| `src/scene-frame.js`、`src/protocol.js` | iframe、握手、訊息的檢查與限流 |
| `src/view.js` | 建立元素的小工具：字一律成為文字節點 |
| `src/speech.js` | 語音只用裝置上的（`localService`），沒有就用短音 |
| `kit/scene-port.js` | 給場景作者複製的檔案；最小範例在檔案開頭 |
| `kit/scene-storage.js` | 框裡沒有 `localStorage` 與 `navigator.locks`，這支給只在這次開啟期間、這一頁有效的。打包時自動放進每一頁，作者不用做事 |
| `dev/hostile/` | 故意作惡的場景，測試用，不部署 |
| `tools/deploy_files.py` | 產生兩個站要放的檔案與 sha256 清單，部署後核對，並定期看守 |

與 `/play/v1` 的往來全部用 `../bridge3d/src/` 與 `../web/src/`。

## 登入失效、換區、換人

畫面只說真的會發生的事。

| 情況 | 玩家看到 | 之後 |
| :--- | :--- | :--- |
| 送出時登入已經失效，伺服器沒有收 | 「未送出」，同一個畫面就能登入 | 同一個帳號重新登入後，字還在輸入列裡，不會自己送出 |
| 送出後沒有回答，接著登入失效 | 「不確定是否送達」 | 伺服器有就接回來；沒有，字還在輸入框裡，再送一次用的是同一個編號 |
| 伺服器已經收到，登入才失效 | 「已送達」 | 同一個帳號重新登入後，結果接回對話紀錄 |
| 另一台裝置先換了區 | 「已換區，未送出。回到本區再送。」 | 字留在原來那個人的輸入框，回到這一區再談話就看得到 |
| 核對舊回合或等待重送時換了區 | 同上 | 同上，不會改送到新的區 |
| 剛取消就再送，伺服器還沒收完上一句 | 「上一句還在收尾，稍後自動重送。」 | 收下就照常等回答；自動重送用完（約 20 秒）還不行，字回到輸入列，說「未送出」，按「送出」再試 |
| 開始寫之後 20 秒、45 秒還沒有回答 | 「還在寫回覆……」「這次比較久，還在寫。」各說一次 | 照常等，隨時可以離開或取消 |
| 回合因為伺服器的問題作廢 | 「結果核對中」 | 同樣的字再送一次，會先查原本那一次 |

**連不連得上，和誰在玩是兩件事。** 斷線時照樣讀得到已經到了的回答，離頁時照樣保存。只有伺服器說「沒有人登入」，上一位玩家的東西才整個收起來：草稿、紀錄、待讀的回答、「還原」、選單、提示、填到一半的表單。這些全在 `shell.js` 的 `me` 和跟它一起做出來的三樣裡，身分一變就整個丟掉、換上一份新的，那幾塊畫面也換回剛開頁的樣子，不必一項一項想到。等伺服器說是同一個人才放回去。這段時間寫的是訪客的，另外放，誰登入都還在；兩邊都有時，新寫的在輸入列，舊的在「回看」。

登入開在另一個視窗（手機是新分頁），這一頁不離開；開之前先把沒送出的字存一份，手機把這一頁收掉也不會不見。先開空白頁、切斷它回到這一頁的 `opener`，再前往登入；結束在 `signed-in.html`，它用 `BroadcastChannel` 說一聲就關掉。那一聲只是「去問一次伺服器」的理由，誰登入了以伺服器的回答為準。沒有登入成功時（取消、不是成員），那個視窗也回到 `signed-in.html` 說原因；結束在文字版的（逾時、換了瀏覽器、舊伺服器），開視窗時在它自己的 `sessionStorage` 做了記號，文字版看到記號與 `login_error` 就轉過去。瀏覽器不讓開視窗時，登入在這一頁進行：沒有成功就回到這一頁，說一次原因，並把 `login_error` 從網址拿掉（`return_paths` 要一模一樣，下一次登入才回得來）。

瀏覽器不讓開視窗時，才離開這一頁去登入。離開之前把還沒送出的字與未定的回合放進這個分頁的 `sessionStorage`，並註明是哪一位玩家（還沒有人登入過時，屬於接著登入的人）。有人登入之後立刻刪除；從第一次按下算起超過 30 分鐘、內容不完整，或不是同一位玩家，就直接丟掉。場景在另一個來源，讀不到。存不下時先不離開，說有幾段字帶不過去，再按一次才走。一句話正在送出、還不知道結果時，也不離開。場景換了版本要重新載入時，用同一套留下。

換成另一位玩家，或同一次登入內角色被重置時：對話、清單、資料使用的視窗全部清空，場景放進一個新的 iframe 從頭開始，不會接手上一位的物品與進度。

資料使用的詢問綁定玩家與說明的版本。視窗開著時說明更新，會換成新的內容與新的按鈕，並要求重新選擇；按在舊按鈕上的那一下不算。伺服器的 `session.accepts` 列出 `consent_version` 時，回答帶著玩家讀到的版本；列出 `turn_zone` 時，每次送出都帶畫面上的區域。沒有列出就都不送，和以前一樣。

## 訊息（第 1 版）

場景載入後對外殼的視窗說 `ready`，外殼回 `hello` 並附上一個 `MessagePort`，之後只走那個 port。場景沒有自己的來源，所以外殼以 `event.source` 是那個 iframe、`origin` 是 `"null"` 來認它，回覆的 `targetOrigin` 只能是 `"*"`——因此外殼送出的訊息裡**不能有任何祕密**，測試守著這一點。場景那邊檢查外殼的 `origin` 與 `source`。不認得的、欄位不對的、代號不在清單裡的，直接忽略。

| 方向 | 訊息 | 意思 |
| :--- | :--- | :--- |
| 場景 → 外殼 | `ready {versions, supports}` | 場景載入了。`supports`：認得 `near`、`progress`、`acts`、`open` 的哪幾樣；沒說的就不用 |
| | `near {npc}` | 玩家站在誰旁邊；`null` 是沒有人 |
| | `meet {npc, held}` | 玩家按了對話鍵；`held`：還按著，放開之後游標才進輸入列 |
| | `busy {on}` | 過場、鳥瞰：現在不能談話 |
| | `carries {on}` | 玩家在場景裡有東西會隨著離頁不見。外殼在他離開前提醒一次；沒有就什麼都不說 |
| | `progress {done}` | 載入到哪裡，0～1。沒有就顯示來回的細線，不編數字 |
| | `failed` | 蓋不起來（沒有 WebGL、檔案沒下載到）：進門畫面馬上給「重試」與「到文字版」。沒說也一樣，接上之後 45 秒進度沒動就給 |
| | `out` | 玩家在場景裡按了 F6：焦點到選單鈕，再按 F6 或 `Esc` 回去 |
| 外殼 → 場景 | `hello {version, reducedMotion}` | 版本與減少動態的設定 |
| | `present {npcs}` | 可以走過去說話的代號。**不代表玩家有登入** |
| | `talk {open, npc, clear}` | 正在跟誰說話。畫面不變矮；`clear` 是畫面從上面算起、沒有被字蓋住的比例，臉要在這裡面。每種版面一個固定值，不透露寫了多少字 |
| | `thinking {npc, on, act}` | 誰在等伺服器的回應，以及這段時間做什麼（清單 `waits` 的代號，每 5.5 秒換一件） |
| | `speaking {npc, on}` | 這個人在想、有回答還沒被聽到，或正在說：場景自己的招呼先安靜，人留在原地，玩家回來找得到 |
| | `time {phase, weather}` | 這一區的時段與天氣 id |
| | `pause {on}` | 進門畫面還在，或外殼正在問玩家別的事 |
| | `open {what}` | 玩家在選單選了場景自己的東西：`map`、`quests`、`bag`、`skills`、`places`、`weather`、`settings` |

沒有任何文字、名字、玩家 id 或回合 id。場景**會**從 `time` 知道玩家人在這一區，以及那裡的時段與天氣（沒登入時是空的），從 `thinking`、`speaking` 與 `talk` 知道對話的節奏。這是讓場景能演出的最少資訊，不要再加。

每秒超過 240 則的部分不看；一秒 3000 則、連續 5 秒超量，或一分鐘重新握手超過 12 次，就把場景拿掉。

## 鍵盤在誰手上

由 `src/keyboard.js` 管，別的地方都不直接改。只看一件事：**外殼有沒有東西開著。**

| 開著 | 鍵盤 |
| :--- | :--- |
| 進門、對話、回看、選單、資料使用，任何一樣 | 我們的。iframe 一律 `inert`，不管焦點在哪 |
| 都沒有 | 場景的 |
| 都沒有，玩家按了疊在畫面上的選單鈕、對話鈕或提示 | 借用，按完就還給場景 |

所以不用告訴玩家鍵盤在誰手上。原則是一句話：**看得到輸入框，打的字就真的會進去。** 焦點在旁邊的按鈕上時直接打字，字也進輸入列；等待與讀回答時沒有輸入框，字母鍵沒有作用。

| 按鍵 | 走路 | 開口 | 讀回答 | 等待 |
| :--- | :--- | :--- | :--- | :--- |
| 對話鍵 | 場景說 `meet`，外殼打開對話 | 打字 | 無 | 無 |
| Enter | 場景的 | 送出 | 還在顯示就先顯示完，再按才翻頁 | 無 |
| 空白鍵 | 場景的 | 打字 | 同 Enter | 無 |
| Esc | 場景的 | 離開 | 離開 | 離開，問題留著 |
| F6 | 到選單鈕 | 到「回看」 | 同左 | 同左 |

新的畫面出現 500 ms 內（資料使用是 700 ms）不受理 Enter 與主要按鈕：那一下是按給前一個畫面的。輸入法組字中的 Enter 與 Esc 是輸入法的。手機不自己叫出鍵盤。

鍵盤是我們的時候，場景的每一種嘗試：

| 場景做什麼 | 結果 |
| :--- | :--- |
| 送 `meet`、`out` | 沒有作用 |
| 送 `near`、`busy`、`carries`，或重新握手 | 記下來，玩家離開對話之後才看得到 |
| 用程式搶焦點（`window.focus()`） | 瀏覽器擋不住，但外殼在下一個工作就拿回來並記一次；十分鐘內第二次，場景被拿掉 |

搶焦點那一瞬間（幾毫秒）剛好按下的那個鍵，仍可能進場景；我們沒有辦法事先擋住。每次剛從場景拿回鍵盤的 1 秒內，第一次不記過：玩家點畫面的那一下可能剛好落在 iframe 裡。

## 場景清單（`scenes.json`）

照 `scenes.example.json` 寫一份，放在外殼頁旁邊。

- `url` 要是 `https://`、固定版本的網址。`deploy_files.py` 產生的目錄名就是內容的雜湊；換版本就是改這一行。
- **`reviewed`：有人審過的那個版本，要和 `url` 裡的版本目錄一字不差。** 沒有這一欄、或版本不同，外殼不開（「場景尚未開放」）；拿掉它，已開著的頁一分鐘內也會關。部署工具拒絕填了別的版本的清單；還沒填時照樣打包並提醒，所以順序是：打場景包 → 審 → 填 `reviewed` → 打外殼包。這是最重要的一道：場景佔滿畫面，畫得出像登入框的東西，所以只開看過的程式。
  - **怎樣才算審過**：有人讀完這個版本目錄裡所有會執行的檔案（或和上一個審過的版本之間的全部差異），確認四件事：沒有要玩家輸入文字、登入，或提到帳號的畫面；沒有「名牌加輸入列」的對話框（場景自己的提示與招呼可以有，和外殼的長得像也沒關係）；沒有往外連線的寫法（包含 WebRTC 與刻意拼湊的字串）；第三方程式庫是官方的那一版。
  - **由誰標**：審的人，不是場景作者，也不是打包的人自己。寫進清單的那個 commit 要說是誰審的、對照哪個上一版。
  - 本機的 `http://localhost` 可以寫 `true`。
- **場景站要在另一個可註冊網域**，不要用本站的子網域：子網域之間仍算同一個網站，請求會帶上玩家的 cookie，也可能在同一個程序。一個主機名稱是另一個的一部分時，外殼與部署工具都拒絕。最後兩段相同（`a.example.com`、`b.example.com`）也拒絕。這個檢查只看最後兩段，不內建 Public Suffix List：`github.io`、`ts.net` 這類公共後綴底下的不同名稱（`a.github.io` 與 `b.github.io`）其實是不同網站，確認之後在那個場景寫 `"separateSite": true`；但多層公共後綴**不會**讓同名變成不同站——`play.example.co.uk` 與 `scenes.example.co.uk` 都在 `example.co.uk` 底下，仍是同一站，不要寫 `separateSite`，要換成不同的可註冊網域；只有 `a.co.uk` 與 `b.co.uk` 才是兩個網站。
- `number`、`title`、`place`：進門畫面的編號與名稱，以及到了哪裡。`cover`：進門的兩張圖（橫、直），放在本站的 `covers/`，不從場景站載入。
- `author`（選填）：場景是誰做的。寫名字，或 `{"name": 名字, "url": "https://…"}`。進門畫面的標題下面會寫「場景：〈名字〉」，選單裡也有一列。只當純文字：最多 40 字，看不見的字會拿掉（所以合字的表情符號會拆開），沒有任何字母或數字就當作沒填；連結只收 `https://`、最長 300 字，不符合就只顯示名字；在新分頁開，帶 `noopener noreferrer`。畫面上不寫連結通往哪個網站，由填清單的人確認。沒有這一欄就什麼都不顯示。
- `zone` 是世界包的區域 id；`npcs` 是代號到世界包裡的名字、身分與代名詞（`pronoun`）。
- `waits`：等這個人回答時輪流做的事，`{"act": 代號, "text": 一句話}`。字和動作是一對，由營運者寫，**只寫看得到的動作**，不寫想法，也不寫會影響劇情的事，免得和伺服器的敘事衝突。場景沒有宣告 `acts` 時動作一律是 `think`。
- `talkKey`：場景的對話鍵叫什麼（預設 `E`），外殼的提示照它寫。
- `closed: true`：這個場景暫時關閉。新開的頁說「3D 場景暫時關閉」並附文字版的連結；已開著的頁在回到分頁、重新連上伺服器，或每分鐘看一次清單時關掉場景。從清單整個拿掉時，已開著的頁也一樣，但新開的人只會看到「找不到這個場景」，所以要關閉就用 `closed`。
- 文字版也讀這份清單：玩家在某個場景的區域時，上方有「3D 場景」的連結。
- `signInHere: true`：登入可以結束在本站。伺服器的 `play.auth.return_paths` 要有**一模一樣**的兩條：`/clients/shell/signed-in.html` 與這個場景的網址（例如 `/clients/shell/?scene=harbor`）。舊伺服器不要開，登入會結束在文字版。

## 部署

```bash
python3 clients/shell/tools/deploy_files.py assets --css 〈字型的樣式表〉 --family 〈原名〉="Shell Text" --licenses 〈授權全文〉 --covers 〈進門的圖〉 --out 〈素材〉
python3 clients/shell/tools/deploy_files.py shell --site https://〈本站〉 --scenes scenes.json --assets 〈素材〉 --out 〈目錄〉
python3 clients/shell/tools/deploy_files.py scene --docs 〈場景的靜態站〉 --three 〈three 套件〉 --files 〈清單〉 --out 〈目錄〉
python3 clients/shell/tools/deploy_files.py check 〈….manifest.json〉 https://〈站〉/〈版本〉     # 部署後，以及之後定期
```

`assets` 的字型檔要放在樣式表同一目錄或其下（連結也看實際位置）。`shell` 的站名用瀏覽器顯示的 ASCII 形式（國際化網域用 Punycode，IPv4 用四段十進位），場景網址不要含 `.` 或 `..` 目錄。

`scene` 遇到框裡會壞的東西就拒絕，並指出檔案與行：行內程式、`onclick=`、`srcdoc`、`meta refresh`、Worker、別的網站的檔案（標籤的各種網址屬性、樣式裡任何一個網址或字串、程式的 `import`／`fetch`）、`three` 以外的裸 import，`dns-prefetch`、`preconnect`、`RTCPeerConnection`，以及不在允許清單裡的檔案種類、或副檔名不是小寫（`.svg`、`.htm`、`.xml`、`.pdf` 會自己開成一頁，沒有政策）。政策一定寫在每一頁 `<!DOCTYPE html>` 的正後面；最後要寫出去的內容會整份再檢查一次，之後不再改動。

**寫死的路徑不能離開場景自己的 `〈版本〉/`。** 政策的 `'self'` 是整個站，不是這個目錄：同一站的別的東西沒有人審過，也不在 `watch` 看的清單裡。頁面、樣式（`url()`、`@import`…）、程式（`import`、`new URL('…', import.meta.url)`、`fetch`）、`.json` 與模型（`.gltf`、`.glb` 的 `uri`）裡的路徑，都照瀏覽器的讀法算（`\`、`%2e%2e`、換行都算），`/` 開頭或 `../` 多到跑出去就拒絕。`<script src>`、樣式表、`modulepreload`、`import`（`three` 自己的檔案也算）與模型的 `uri` 指到的檔案還必須在清單裡。

打包時只檢查原始碼裡寫得出來的地址，不執行程式。請求裡的 `new URL` 要給基底就寫 `import.meta.url`；樣板開頭的複合運算可能給出空字串，後面的路徑也會當開頭檢查。變數開頭（如 `` `${dir}/a.json` ``）和函式別名仍要人工審查。執行時擋跨站請求的是 CSP，不是這道檢查；同站其他目錄不受 `'self'` 隔離。

**頁面、樣式與程式只收一種平常的寫法**：瀏覽器可能讀成別的意思的，不管有沒有害都拒絕，訊息會說哪一行、怎麼改。常碰到的：

| 寫法 | 改成 |
| :--- | :--- |
| `<title/>`、`<div/>`、`<script/>` | 寫結束標籤。只有 `<br/>` 這類本來就沒有結束標籤的，和 SVG 的圖形可以自閉合 |
| 文字或屬性值裡的 `<` | `&lt;` |
| `<script>`（JSON 也是）或 `<style>` 裡的 `<!--` | JSON 寫 `\u003c!--`，其他拿掉 |
| SVG 裡放 HTML（`foreignObject`、`desc` 裡的標籤）、SVG 裡的 `<style>`／`<script>`、MathML、`<template>`、`<iframe>` | 不收；收哪些標籤見工具裡的 `HTML`、`SVG`、`ISLANDS` |
| 樣式裡字串以外的 `\`、跨行的字串、沒關的註解 | 換個名字、寫在同一行、關好 |
| 程式裡 `}` 後面接 `/`、`-->`、`#!` | 加括號、拆開寫、拿掉 |
| 一行以名字結束（`let a`、`break`、`x = a`…）或 `import './a.js'` 沒有分號，下一行以 `/` 開頭：看不出是除號還是正規式 | 補上分號；真的是除法就把 `/` 寫在上一行的最後 |
| `/assets/x.js`、`three/addons/../…` | 從這個檔案算起的相對路徑；`three/addons/` 後面直接寫檔名 |
| `fetch('../x.json')`（從頁面算起，不是從程式算起），有哪一頁會因此跑出 `〈版本〉/` | `fetch(new URL('../x.json', import.meta.url))` |
| 變數裡放一條從這支程式算起的路徑（`const A = '../../x.js'`），而從頁面算會跑出 `〈版本〉/` | `const A = new URL('../../x.js', import.meta.url)` |
| `import('./a' + b)`、`import(a ? './b.js' : './c.js')`、`import(路徑('b.js'))`：`import()` 裡有字串，又不是單獨一個 | 一個寫完的名字，或一個樣板 `` import(`./a${b}`) `` |
| `import.source(…)`、`import.defer(…)` | 一般的 `import` |
| `fetch`、`new URL` 這類呼叫的第一個引數裡，字串前面是標記樣板的標記（`` raw`/x` ``）、`yield` 或展開的 `...` | 直接寫網址 |
| `<base>` | 不收，路徑一律從這一頁算起 |
| 屬性值裡的 `&#13;`、`&#12;` | 空白 |
| 不是 JSON 的 `.json`、不是第 2 版、長度不符或區塊未對齊 4 位元組的 `.glb` | 重新匯出 |
| 程式裡寫得不平常的外站網址（`HTTPS:`、`//…`、跳脫字元） | 直接寫 `https://…`（只能當連結；`import`、`fetch` 一律不收） |

每一頁會用到的模組都寫成 `<link rel="modulepreload">`，瀏覽器一次就能全部開始下載，不必一層一層才發現。用到 IndexedDB、Cache、cookie、`navigator.locks` 時只提醒，不擋。程式 import 了清單沒有的檔案也拒絕；刻意不帶的寫 `- docs/…  # 原因`，那個 `import()` 會改成一定失敗。**只認得寫死的檔名和直接寫出來的呼叫**：`import(變數)`、`img.src = 變數`、拼出來的路徑（含樣板插值裡的任意運算式）看不出指到哪裡，`const f = fetch`、`globalThis["fetch"]` 這樣換個名字的呼叫也認不出來，要靠審的人看；程式的字串裡再包一段 HTML 或 CSS（`innerHTML = '<script src=…>'`、`style.textContent = '@import …'`）也不會拆開來查，一樣要靠人看。`check` 對網址核對時，除了每個檔案的 sha256，還看少了也不會有人發現的標頭：場景檔案的 `Access-Control-Allow-Origin: *`；外殼頁的 `default-src 'none'`、`script-src 'self'`、`style-src 'self'`、`font-src 'self'`、`img-src 'self'`、`connect-src 'self'`、`worker-src 'none'`、`form-action 'none'`、`base-uri 'none'`、`frame-ancestors 'none'`、`frame-src`（`signed-in.html` 沒有 iframe，不強制），以及 `Referrer-Policy: no-referrer`、`X-Content-Type-Options: nosniff`；文字版的 `/` 核對兩份 README 共有的指令（不強制 `font-src` 或 `frame-src`）；本站每一頁與檔案核對 `Cache-Control`，字型更要有 `immutable` 且 `max-age` 夠長。同名的標頭送了兩次、同一份政策裡同一個指令寫了兩次，都會報出來（只讀第一個會漏掉後面那個）。政策裡多出來的指令，除了 `'none'` 和 `upgrade-insecure-requests` 都算不符：`script-src-elem`、`object-src` 這類會蓋過上面那些。玩家實際打開的 `/` 與 `/clients/shell/`，以及兩個 `index.html`，也各取一次，內容要和它們的 `index.html` 相同，並且有 `nosniff` 與上面各自的標頭。

字型的檔名就是內容的雜湊，所以 `/clients/shell/fonts/` 要長期快取（`max-age=31536000, immutable`，`check` 最少收 30 天），其他照舊每次都問；`check` 兩樣都核對。字型一定連同授權全文一起放，少了 `assets` 就拒絕。怎麼取得見下一節；沒有 `--assets` 也能部署。

外殼頁的標頭，`/clients/shell/signed-in.html` 也用同一份（其他檔案照文字版的 README）：

```text
Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; frame-src https://〈場景站〉/〈版本〉/; worker-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'
Referrer-Policy: no-referrer
X-Content-Type-Options: nosniff
```

**本站的每個 `.html`、`.js`、`.css`、`.json`（文字版也是）都要送 `Cache-Control: no-cache`**，`check` 會核對。沒有這個標頭時，瀏覽器可能拿舊的檔案配新的檔案，整頁就不會動。切換目錄的那一刻也會：所以打包時把同一個編號寫進頁面、樣式與兩支入口，`main.js` 先比對，不同就重新載入，五分鐘內最多兩次。場景站的檔案在版本目錄裡，可以長期快取。

場景的政策由工具寫進每一頁的 `<meta>`，所以不能設標頭的靜態站也能用：

```text
default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' blob:; media-src 'self'; font-src 'self'; worker-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; webrtc 'block'
```

`frame-src` 只放行清單上的那個版本，所以同一個場景站上的其他頁面（沒打包過的、別的專案）載不進框裡；換版本時這個標頭要一起換，`shell` 子命令會印出來。`webrtc 'block'` 是給以後的：Chromium 159 還不認得，主控台會有一行提醒，見「擋不住的」。

**場景站的每個檔案都要送 `Access-Control-Allow-Origin: *`**（GitHub Pages 本來就會送）：沒有來源的頁面載入模組、模型與貼圖都要靠它。能設標頭時，再加 `Content-Security-Policy: frame-ancestors https://〈本站〉` 與 `X-Content-Type-Options: nosniff`。場景站不要設任何 cookie。反向代理要原樣傳遞 `X-Seed-View` 與 `X-Seed-View-Checked`。

外殼站絕對不要放場景的檔案，也不要從場景站載入任何東西。

### 字型與進門的圖

都不在這個倉庫裡：字型切好約 5 MB，圖是每個場景自己的。沒有它們，頁面用裝置上的字型，進門畫面沒有圖，其他照常。

外殼認得兩個字型名稱：`Shell Text`，以及補它缺字的 `Shell More`。我們用的兩套都是 SIL Open Font License 1.1，可以自由使用、切割與隨網站提供，**條件是附上版權聲明與授權全文**，也不能把字型單獨拿去賣；換成別的字型時，先看它的授權。

| 名稱 | 字型 | 取得 | 授權全文放成 |
| :--- | :--- | :--- | :--- |
| `Shell Text` | 霞鶩文楷 TC（LXGW WenKai TC）Bold | [原作者](https://github.com/lxgw/LxgwWenkaiTC)，或 [google/fonts 的 `ofl/lxgwwenkaitc`](https://github.com/google/fonts/tree/main/ofl/lxgwwenkaitc) | `licenses/lxgw-wenkai-tc.txt` |
| `Shell More` | 昭源黑體（Chiron Hei HK），字重 450 | [原作者](https://github.com/chiron-fonts/chiron-hei-hk)，或 [google/fonts 的 `ofl/chironheihk`](https://github.com/google/fonts/tree/main/ofl/chironheihk) | `licenses/chiron-hei-hk.txt` |

授權全文是下載處的 `OFL.txt`，原封不動改個檔名。轉成網頁字型（要 `pip install fonttools brotli`）：

```bash
mkdir -p 〈字型〉/licenses
fonttools varLib.instancer 'ChironHeiHK[wght].ttf' wght=450 --output ChironHeiHK-450.ttf
pyftsubset LXGWWenKaiTC-Bold.ttf --unicodes='*' --flavor=woff2 --output-file=〈字型〉/text.woff2
pyftsubset ChironHeiHK-450.ttf --unicodes='*' --flavor=woff2 --output-file=〈字型〉/more.woff2
cat > 〈字型〉/fonts.css <<'EOF'
@font-face{font-family:"WenKai";src:url(text.woff2) format("woff2");font-display:swap}
@font-face{font-family:"Chiron";src:url(more.woff2) format("woff2");font-display:swap}
EOF
python3 clients/shell/tools/deploy_files.py assets --css 〈字型〉/fonts.css --family WenKai="Shell Text" --family Chiron="Shell More" --licenses 〈字型〉/licenses --covers 〈進門的圖〉 --out 〈素材〉
```

這樣每套是一個好幾 MB 的檔案。正式站應該再切成許多小塊：每塊用 `--unicodes=` 指定一段字，在樣式表各寫一條帶 `unicode-range` 的 `@font-face`，介面用字與最常用的字放第一塊，瀏覽器就只下載用得到的。

`--covers` 是一個圖檔目錄，檔名對應清單的 `cover`；沒有圖就不寫這個選項。圖要自己有權使用。

## 上線、換版、關閉

**第一次上線**

1. 放場景站的版本目錄，跑 `check`。
2. `server.json` 的 `play` 一次加好這兩項，再重新啟動 seed-server：

   ```json
   "play": {"auth": {"return_paths": ["/clients/shell/?scene=〈場景〉", "/clients/shell/signed-in.html"]}, "travel": {"open_zones": ["〈場景的 zone_id〉"]}}
   ```

   `auth` 是**合進原有的那一個物件**，不要另外貼一份，否則 Discord 的設定會消失。伺服器已經升級、GM 後台用同一個 commit 重裝之後才加。第二項讓新玩家在 3D 頁按一下「直達〈地點〉」就能到，不必一區一區走過去。退回沒有這些設定的舊伺服器，要先拿掉它們、先關閉 3D；玩家用過直達之後，舊版讀不了他們的存檔，照伺服器的退版流程做（`server/README.md`）。
3. 反向代理設好上面的標頭。本站的檔案放進**新的目錄**，用切換目錄的方式上線（清單裡寫 `signInHere: true`），舊目錄留著，跑 `check`。
4. 用清單上的網址走一次，不要自己加參數：登入、走近、說話、回文字版。

**退回本站**：切回舊目錄。這一包也換掉文字版的檔案，所以 `closed` 只關得掉 3D，文字版出問題要用這個方法。

**換場景的版本**

1. 放新的版本目錄，**舊的先不要刪**，跑 `check`。
2. 外殼頁的 `frame-src` 先同時列出新舊兩個版本，再換 `scenes.json`。整行由工具印出來，核對時也用同一個選項：

   ```bash
   python3 clients/shell/tools/deploy_files.py check 〈shell.manifest.json〉 https://〈本站〉 --beside https://〈場景站〉/〈舊版本〉/
   ```
3. 舊的目錄至少留一週：還開著舊頁的玩家換頁（例如 Boss 頁）時要用。開著的頁最多一分鐘內會發現清單換了版本，請玩家重新載入；還沒送出的字照登入那一套留下來。之後再刪舊目錄，把 `frame-src` 改成只列新的，不加 `--beside` 再跑一次 `check`。

**定期看守**

```bash
python3 clients/shell/tools/deploy_files.py watch 〈場景的 manifest.json〉 --scenes 〈站上的 scenes.json〉 --state 〈記錄檔〉      # 建議每 1～2 分鐘
python3 clients/shell/tools/deploy_files.py watch 〈舊版的 manifest.json〉 --scenes 〈站上的 scenes.json〉 --state 〈另一個記錄檔〉 --beside https://〈場景站〉/〈舊版本〉/
```

每次核對會執行的檔案，一天一次核對全部（`--all`：現在就全部）。每個版本目錄網址各查一次、分開記次數。首次只有一站時，`--state` 原檔名由旁邊的 `.base` 檔記明歸屬，其他網址在檔名後加網址雜湊；舊記錄無歸屬時不用它，改用雜湊檔。關閉前重讀清單，只關閉仍指向出問題目錄的場景。排程重疊時，依核對完成順序記次數；記錄檔旁的 `.〈記錄檔名〉.lock` 請保留。

| 結束代碼 | 意思 |
| ---: | :--- |
| 0 | 和清單相符 |
| 1 | 有任何一個檔案的內容或標頭不符，隔 20 秒再看一次還是一樣或讀不到（其他檔案讀不讀得到都不影響），或連續 3 次讀不完整：已經在 `scenes.json` 寫上 `"closed": true`。只改這一項，先寫暫存檔再換；重新開放要人來做。**寫不進去時印出 `NOT CLOSED`，要馬上手動關** |
| 2 | 參數或檔案不對，或目錄寫不進去（每次一開始就試，不等到出事才發現） |
| 3 | 有檔案讀不到、其餘相符：什麼都不改，只回報。`--state`（必填，每份清單一個）記次數 |

1 與 2 都要通知人。**這個帳號只該寫得到 `scenes.json`**：站上的 `clients/shell/scenes.json` 做成連結，指到只放這一個檔案的目錄，帳號只給那個目錄的讀寫權；`watch` 會寫到連結指的地方。關閉時會在清單旁留下固定的 `.scenes.json.lock` 讓不同排程輪流寫，不要刪；一開始就拿不到鎖是 2；要關閉時才拿不到是 1，並印出 `NOT CLOSED`。並存期間，每一個還在 `frame-src` 裡的舊版本都用 `--beside` 各跑一份：舊版不符時，一樣關掉清單上現在那一版，因為改得了舊的就改得了新的。只對特定玩家送出不同內容的情況，看守看不出來。

**關閉 3D（文字版不受影響）**

1. 清單的那個場景加 `"closed": true`，重新產生本站的檔案並放上去。急的時候直接改站上的 `clients/shell/scenes.json` 也可以，之後補做。
2. 開著的頁最多一分鐘內會關掉場景。要立刻停，再把場景站的版本目錄改名；已經載入的畫面仍會留到上一步生效。
3. 重新開放時拿掉 `closed`。玩家按「重試」就回來。

## 擋不住的

- **場景可以在自己的畫面裡畫一個像登入框的東西。** 技術上擋不住，靠四層：只開審過的那個版本（`reviewed`）；`watch` 定期核對，不符就關；真的登入一定是 Discord 自己的視窗，看得到網址；外殼從來沒有密碼欄，進門畫面與操作說明都這樣寫。審過的那一版裡，CSP 只准連場景自己的站；但 CSP 寫在場景自己的檔案裡，**場景站的內容整個被換掉時，連線就不受限**，打進去的字送得出去。所以真正的信任根是場景站的推送權限：要鎖好。剩下的是被換掉到關閉之間的那段時間，最長是一輪核對加 20 秒，再加已開著的頁的一分鐘。
- 場景可以把畫面弄慢。多數瀏覽器把不同網站放在不同程序，外殼不受影響；沒有這種隔離的瀏覽器會一起變慢。
- 場景可以對 `/play` 送出讀不到回應的請求。沒有來源的頁面帶不了玩家的 `SameSite` cookie，也沒有 CSRF 值，伺服器不會受理。
- **場景可以用 WebRTC 把它知道的東西送出去。** CSP 沒有生效的辦法可以擋（`webrtc 'block'` 在 Chromium 159 實測無效），沙箱與 Permissions Policy 也沒有這一項。打包工具會拒絕看得出來的寫法，刻意隱藏的擋不住。場景知道的只有代號與開關，沒有玩家的帳號與對話。
- 走路時，場景可以替玩家打開對話。它不能指定文字，也不能替玩家按送出，打開之後也關不掉。

## 在本機試

```bash
python3 clients/bridge3d/dev/serve.py --docs 〈場景的靜態站〉 --scenes 〈scenes.json〉 --speaking --zone 〈zone_id〉=〈名稱〉 \
        --three 〈解開的 three 套件〉 --rewrite --csp scene      # 這三個：和部署後一樣的限制
```

兩個站：`http://127.0.0.1:8790`（外殼與文字版）、`http://localhost:8792/〈隨機字串〉`（場景）。清單裡的 `{scenes}` 會換成後者。場景站必須開放跨來源讀取，隨機字串讓你同時逛的其他網站猜不到還沒公開的場景在哪裡；每次啟動都不同。先在文字版登入、建立角色，再開 `/clients/shell/?scene=〈場景〉`。加 `--hostile` 可以開惡意場景，加 `--assets 〈素材〉` 用上字型與進門的圖。

## 測試

```bash
node --test clients/shell/tests/*.test.js
python3 clients/shell/tools/test_deploy_files.py
# 對真的 seed-server（腳本模型）：走近、說話、作廢、更正、換區、登入失效。要有 PyYAML 與 markdown-it-py（pip install pyyaml "markdown-it-py>=4.3,<5"）
SEED_CHECKOUT=〈有 play API 的 checkout〉 SEED_PYTHON=〈python〉 node --test clients/shell/tests/server/*.js
```
