# GM 後台

給伺服器管理者（GM）的網頁：看伺服器、玩家與世界的狀態，做 `seed-server play admin` 做得到的事。它是一支獨立的程式，和 seed-server 跑在同一台主機、用同一個使用者：它掛了不影響遊戲，遊戲重啟時它照常能看。

- **讀**：唯讀打開 `<data>/play/` 的紀錄檔，不拿伺服器的任何鎖。讀不到或損毀就在畫面上說讀不到，不會當成零。
- **做**：把指令檔放進 `<data>/play/admin/inbox/`，由執行中的伺服器執行並回覆，格式與 `play admin` 相同（RFC-0004 §2.14）。`<data>` 底下的其他檔案一個都不寫。
- **連線**：只聽 `127.0.0.1`，前面由 Tailscale Serve 提供 tailnet 內的 HTTPS 與登入身分。

## 頁面

| 頁 | 內容 |
| :--- | :--- |
| 總覽 | 伺服器健康、是否暫停、上線人數、今日回合與作廢原因、近 24 小時趨勢、回合耗時、近期錯誤、備份時間、磁碟空間 |
| 玩家 | 角色名、區域、回合數、最後活動、是否同意蒐集資料、今日額度；搜尋與排序。單一玩家頁可以移區、登出所有裝置、重置角色、刪除行動資料 |
| 世界 | 暫停與恢復新回合、現在進行中的事與停止它、各區的時段、天氣、旗標與在場的人、公告與發公告 |
| 用量 | 近 30 天的模型 token 與費用：每日趨勢（分尖峰與離峰）、依用途、區域、模型；到長度上限的次數；試算 |
| 紀錄 | 部署設定指定的來源（Markdown 目錄或檔案、JSON Lines 檔），唯讀、一律純文字。頁名由 `records_title` 決定 |

頁尾另有「稽核紀錄」：最新 200 行，只能看。

有幾個數字是推算的，畫面上也這樣寫：

- **上線**：近 5／15 分鐘內，session 有被使用（伺服器每分鐘最多記一次）或送過回合。算的是**送出**的時間，不是做完的時間：排隊很久、或重啟時才作廢的回合，不會讓早就離開的人變成上線。
- **伺服器健康**：每 20 秒問一次，最多等 8 秒。「連不上」是沒有人在聽；「回應很慢」是連得上，但 8 秒內沒回答。重置、刪除與暫停之前會即時再問一次；這時沒有回答，重置與刪除就不收。
- **讀不全**：有玩家檔讀不到或損毀時，人數與回合數寫「至少 N」；一筆都沒讀到寫「讀不全」，不會寫 0。
- **世界包的警告**：後台自己讀一次 `pack` 指的世界包，檢查出的警告列在世界頁，總覽寫有幾個。伺服器對這些照常提供，`/health` 仍是 `ok`，只在啟動日誌寫一次；其中「名稱提早說出還不能登場的人」會讓 `seed audit --strict` 失敗。沒有設定 `pack` 就看不到，要看伺服器的啟動日誌。
- **進行中與排隊**：回合紀錄檔裡狀態是 `running`、`queued` 的筆數。伺服器當掉之後，這些紀錄會停在那裡，直到下次啟動。
- **現在進行中的事**：來自世界存檔。名稱、期限、計數與「停下來會怎樣」要對照世界包，沒有設定 `pack` 時只寫代號。「停止事件」不必選是哪一件，也不必填理由；它只對畫面上那一件有效，所以兩個人先後按，不會把收尾也一起停掉。
- **回合數與趨勢**：依現存的回合紀錄。24 小時的圖照時鐘的整點分格，最後一格是還沒過完的這個小時。每人最多保留 300 筆，被刪除、重置或到期的不在內。
- **備份**：`backup.path` 是檔案時，它的修改時間就是最後成功時間（由備份腳本在成功後 `touch`）；是目錄時，只能用最新檔案的時間估計。

伺服器沒有版本的紀錄，由部署寫在 `server.version_file`。舊版伺服器沒有用量紀錄，畫面寫「沒有紀錄」。

世界時間寫成「第 N 日 HH:MM」。一日從 06:00（上午開始）起算，和玩家看到的日數相同；只有一日是 24 小時、而且有「下午」這個時段的世界才換算得出時刻，其他只寫時段名稱。

## 安裝（Linux）

需要 Python 3.11 以上。**先啟動過一次 seed-server**：`<data>/secrets` 由它建立，還不在時後台無法確認 systemd 有沒有擋住它，預設不啟動。用伺服器的使用者執行（`<data>` 是 `0700`，別人讀不到）：

```bash
APP=/srv/seed/gm-console-app                                          # 後台的程式與設定
python3 -m venv $APP/venv
PYTHON=$APP/venv/bin/python sdk/python/dev-install.sh                 # SDK；以可編輯方式安裝，這個 checkout 要留著
$APP/venv/bin/python -m pip install --no-deps ./server/seed-server ./server/gm-console
cp server/gm-console/deploy/gm-console.example.json $APP/gm-console.json           # 再改裡面的值
chmod 600 $APP/gm-console.json
mkdir -m 700 /srv/seed/gm-console                                     # 設定裡的 state：稽核紀錄放這裡
( umask 077; mkdir -p /srv/seed/data/play/admin/inbox /srv/seed/data/play/admin/done )      # 指令目錄
ls -ld /srv/seed/data/play/admin/inbox /srv/seed/data/play/admin/done # 兩個都要在，擁有者是伺服器的使用者；少一個 unit 就起不來
$APP/venv/bin/seed-gm-console --config $APP/gm-console.json --check
```

**升級伺服器時，同時重裝後台**（重跑上面兩行安裝，再重啟）。後台比伺服器新時，重置與刪除會說「沒有在接收營運指令」而不收：那個版本的伺服器還沒有 `admin/server.json`（見「動作的結果」）。

- **先更新伺服器，再更新後台。** 反過來的空檔裡，舊伺服器會忽略移區指令的角色條件。
- **伺服器要降回沒有 `admin/server.json` 的版本時**，停機後先刪掉 `<data>/play/admin/server.json`（正常停機會自己移除，當掉的話會留著）。留著它，後台會以為伺服器看得懂條件而收下重置。真的發生時，結果會寫「伺服器的版本比後台舊，沒有核對」。
  同時看一下 `<data>/play/admin/inbox/`：`grep -lE '"only"|"reset"|"delete-actions"' *.json` 列出的檔都刪掉，記下是哪些，需要的話之後重下。舊版不認得條件與期限，啟動時會直接執行；後台送的移區（`move`）也帶條件，會移到換過的角色。
- **更早的版本留下的 `reset`、`delete-actions` 指令檔**，伺服器啟動時一律拒絕，不會執行。日誌會寫是哪一種、哪一個檔（搜尋 `left before this start`，總覽的「近期錯誤」也看得到），需要的話重下一次。

後台用自己那份 `seed-server` 套件讀 `server.json`；伺服器多了新的設定鍵而後台沒有更新時，會讀不懂整個檔，總覽頁會警告，並且不顯示額度上限與同意狀態。

常駐用 systemd **system unit**：`deploy/gm-console.service.example`，改掉標了 `<-` 的行。它以 `User=` 指定的一般使用者執行，讓整個檔案系統唯讀，只有指令目錄（`inbox`、`done`）與稽核目錄可寫，擋住 `<data>/secrets`，也不能連到主機以外。

**不要改成 user unit（`systemctl --user`）。** 有些主機不讓一般使用者開 user namespace（例如 Ubuntu 24.04 的預設），這時 user unit 的檔案限制會無聲失效：程式照常啟動，結束碼是 0，但資料目錄照樣能寫、祕密照樣能讀。加 `PrivateUsers=yes` 也一樣。

**刪掉 `<data>/secrets` 重新產生之後，重啟後台。** systemd 擋住的是它啟動時的那個目錄；執行中把目錄刪掉重建，新的那個沒有被擋住。

#### 確認限制有生效

後台啟動時會自己檢查，而且不改動任何檔案。範例設定是 `"confinement": "refuse"`：限制沒生效就不啟動。設成 `warn` 則照常啟動，並在日誌與總覽頁警告。

```bash
sudo systemctl is-active gm-console                  # 預期：active。不是的話（failed、activating）就是沒有在跑，看完整的日誌
# 只看這一次啟動說的（不加這個條件，看到的可能是上一次成功的那一行）
sudo journalctl _SYSTEMD_INVOCATION_ID="$(systemctl show -p InvocationID --value gm-console)" -g confined --no-pager
#   預期只有：gm-console: confined: <data> cannot be written but for the command directory, and its secrets cannot be read
#   失效：    WARNING: not confined: the service manager's limits are not in force (data_writable, secrets_readable)
#   還有：    secrets_missing（<data>/secrets 還不在：先啟動一次 seed-server，再啟動後台）、secrets_unknown（它不是目錄，或看不了）
#   都沒有：  不算通過，看完整的日誌

# 再從外面驗一次：進到它的檔案系統，用它的使用者試（路徑與使用者換成你的）
PID=$(systemctl show -p MainPID --value gm-console)
IN="sudo nsenter -t $PID -m -S $(id -u seed) -G $(id -g seed)"
$IN touch /srv/seed/data/play/probe                  # 預期：Read-only file system
$IN ls /srv/seed/data/secrets                        # 預期：Permission denied
$IN test -w /srv/seed/data/play/admin/inbox && echo ok          # 預期：ok
```

前兩個指令只要有一個成功，限制就是沒生效；先停掉後台再查原因（`touch` 若成功，記得刪掉 `probe`）。

從備份放回整個 `<data>` 之後，要重新啟動後台：它開著的是舊的那個目錄。

### 設定

| 鍵 | 說明 |
| :--- | :--- |
| `data`、`state`（必填） | 伺服器的 data 目錄；後台自己的目錄（稽核紀錄）。兩者不可以互相包含 |
| `allowed_logins`（必填） | 可以進來的 Tailscale 登入名稱，寫全名，不收萬用字元。空的就拒絕啟動 |
| `allowed_hosts`（必填） | 瀏覽器網址列上的主機名與埠，例如 `server.example.ts.net:8443`。空的就拒絕啟動 |
| `port` | 本機的埠，預設 8790。位址固定是 `127.0.0.1`，不能設定 |
| `title`、`records_title` | 後台標題、第 4 頁的名稱 |
| `timezone` | 畫面顯示的時區，預設 `UTC` |
| `server.health_url` | 只接受本機位址的 `/health` |
| `server.config` | 伺服器的 `server.json`。用來知道每日額度、重置時區、目前的同意版本；不設就不顯示上限，也不顯示今日費用、近 30 天與試算（用量檔的日期照伺服器的時區，不知道時區就不知道是哪幾天），只照檔案的日期列出每日費用 |
| `server.logs` | 日誌檔，或放 `*.log` 的目錄（也讀剛輪替出來的 `*.log.1`；讀最新 3 個檔，每個最後 1 MiB）。畫面會寫從什麼時候讀起，更早的看不到。內容重疊的快照只算一次，但每行要有時間。容器部署要自己把 `docker logs --timestamps` 寫成檔案 |
| `server.version_file` | 部署時寫的一行文字 |
| `pack` | 世界包目錄。用來顯示區域名稱、時段、天氣與檢查的警告；不設就只有 id |
| `prices` | 價目表，見下面「費用」；不設就只顯示 token。不可以在 `data` 裡 |
| `backup.path`、`backup.max_age_hours` | 見上；超過時數以紅字顯示，預設 26 |
| `confinement` | 啟動時發現 systemd 的檔案限制沒生效要怎麼辦：`refuse`（預設，不啟動）或 `warn`（警告並照常啟動，要自己寫明） |
| `content_turns` | 「查看內容」一次給幾個回合，1～20，預設 5 |
| `records` | 紀錄來源：`id`、`title`、`path`、`format`（`markdown` 或 `jsonl`）。路徑不可以在 `data` 裡，也不可以是符號連結；目錄裡的連結，以及還有別的名字的檔案（硬連結）不列出，頁面會寫有幾個。**只能放 GM 不必填理由就能看的東西**，見「隱私」 |

### 費用

費用一律依 OpenRouter 的牌價換算，不管實際走哪個供應商或訂閱方案。伺服器只記 token，後台顯示時才換算。

價目表是部署自己的檔案（範例 `deploy/prices.example.json`，裡面的模型名與價格都是示意，不是牌價）。每筆有伺服器 `models.json` 裡的模型名、OpenRouter 的 id、每 token 的美元價格，以及生效日（UTC）。

- **歷史不會變**：價格變了就加一筆，不改舊的。過去的用量照當天有效的那一筆算。
- **尖峰與離峰**：`overrides` 照 OpenRouter 給的原樣保存。依時鐘的時段價會套用，星期與時間以 UTC 判定，每個回合用它開始那個小時的價格。紀錄只到小時，所以價格若不在整點換，用那個小時開始時的價格，畫面標「約」。依提示長度分級的價格不套用，因為紀錄裡沒有每次呼叫的長度。
- 快取沒有另外的價格時，照一般輸入算。推理 token 已含在輸出裡。
- 價目表沒有的模型只顯示 token，並在畫面上列出來，不當成 0 元。
- **「每回合平均」與試算只用價格與用量都完整的回合。** 有任何一次呼叫沒有價格、沒回報用量（包括失敗的呼叫：請求可能已經計費）、沒說多少輸入是快取而價格又因此不同，或停機時還沒回來，那個回合就不列入，畫面會寫有幾個。

金額分三種寫法：

| 寫法 | 意思 |
| :--- | :--- |
| `$0.0123` | 全部都知道。`$0` 是真的沒有花錢 |
| `至少 $0.0123` | 只含已知的部分，有些呼叫沒有價格或沒有用量，或有用量檔、有幾行讀不到。實際不會比它低 |
| `—` | 不知道，不是 0 |

快取命中與推理占比，只算**有回報**的呼叫；沒說的不當成 0。每日明細裡「沒有紀錄」是那天沒有用量檔（還沒升級、或沒有人玩），不是零個回合。固定價（不分時段）的模型另外列，不算離峰。

更新用 `seed-gm-prices`，它只讀 OpenRouter 的公開清單，不需要金鑰：

它以**專屬的使用者**執行（下面的 `seed-prices`），不是伺服器的使用者：這是唯一會連外的程式，不該讀得到伺服器的檔案，也不該連得到後台。價目是公開資料，檔案是 `0644`，後台讀得到。

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin seed-prices
sudo install -d -o seed-prices -g seed-prices -m 755 /srv/seed/gm-prices
sudo cp server/gm-console/deploy/gm-prices@.service.example /etc/systemd/system/gm-prices@.service      # 改掉標了 <- 的行
sudo cp server/gm-console/deploy/gm-prices.timer.example /etc/systemd/system/gm-prices.timer
sudo systemctl daemon-reload

gm_prices() {      # 帶參數跑一次，印出它說了什麼；0 是成功，不是 0 就是失敗，或有價格沒查到
  local id status args="" arg value model
  # 參數會整行寫進 systemd 的 EnvironmentFile（會解讀引號與反斜線），ExecStart 再把 $GM_PRICES_ARGS 切成字：只收
  # --map 模型=vendor/id、--from YYYY-MM-DD、--retire 模型三種，值只許英數與 . _ - / =；換行（能多寫出一行環境
  # 變數）、空白、引號、反斜線、$、--file 及其他一律拒絕，什麼都不寫。
  while [ "$#" -gt 0 ]; do
    arg=$1; shift
    case $arg in
      --map)
        [ "$#" -gt 0 ] || { echo "gm_prices: --map 後面要 模型=vendor/id" >&2; return 2; }
        value=$1; shift
        case $value in *=*) ;; *) echo "gm_prices: --map 只收 模型=vendor/id" >&2; return 2 ;; esac
        model=${value%%=*}
        case $model in ''|-*|*[!A-Za-z0-9._/-]*) echo "gm_prices: --map 的模型名稱只許英數與 . _ / -" >&2; return 2 ;; esac
        value=${value#*=}
        case $value in */*) ;; *) echo "gm_prices: --map 的 id 只收 vendor/name" >&2; return 2 ;; esac
        case ${value%%/*} in [a-z0-9]*) ;; *) echo "gm_prices: --map 的 id 只收 vendor/name" >&2; return 2 ;; esac
        case ${value#*/} in [a-z0-9]*) ;; *) echo "gm_prices: --map 的 id 只收 vendor/name" >&2; return 2 ;; esac
        case ${value#*/} in */*) echo "gm_prices: --map 的 id 只收 vendor/name" >&2; return 2 ;; esac
        case $value in *[!a-z0-9._/-]*) echo "gm_prices: --map 的 id 只收 vendor/name" >&2; return 2 ;; esac
        args="$args --map $model=$value" ;;
      --from)
        [ "$#" -gt 0 ] || { echo "gm_prices: --from 後面要 YYYY-MM-DD" >&2; return 2; }
        value=$1; shift
        case $value in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) echo "gm_prices: --from 只收 YYYY-MM-DD" >&2; return 2 ;; esac
        args="$args --from $value" ;;
      --retire)
        [ "$#" -gt 0 ] || { echo "gm_prices: --retire 後面要模型" >&2; return 2; }
        value=$1; shift
        case $value in ''|-*|*[!A-Za-z0-9._/-]*) echo "gm_prices: --retire 只收模型名稱（英數與 . _ / -）" >&2; return 2 ;; esac
        args="$args --retire $value" ;;
      *)
        echo "gm_prices: 不接受的參數：$arg（只收 --map、--from、--retire）" >&2; return 2 ;;
    esac
  done
  id=$(date +%s)_$$_$RANDOM                            # 每次都是自己的一個 unit、自己的參數檔
  sudo install -d -m 700 /run/gm-prices || return
  if ! printf 'GM_PRICES_ARGS=%s\n' "${args# }" | sudo tee "/run/gm-prices/$id" >/dev/null; then
    sudo rm -f "/run/gm-prices/$id"; return 1          # 只寫了一半的也不留
  fi
  sudo systemctl start "gm-prices@$id.service"; status=$?       # 會等它跑完；有價格沒查到時不是 0
  sudo journalctl -u "gm-prices@$id.service" -o cat --no-pager
  sudo rm -f "/run/gm-prices/$id"                      # 沒有真的跑起來時，也不會留下
  sudo systemctl reset-failed "gm-prices@$id.service" 2>/dev/null
  return "$status"
}
```

第一次要告訴它哪個模型對應哪個 id。下面三行是示意，**先換成你自己的**：左邊是 `models.json`（或 `--models` 指定的檔）裡的模型名稱，右邊是 OpenRouter 上查得到的 id。填錯的也會記下來每天重查，要用 `--retire` 拿掉。

```bash
gm_prices --map text-model-a=vendor-a/text-model-a-1214 \
          --map decision-model-a=vendor-b/decision-model-a \
          --map embedding-model-a=vendor-c/embedding-model-a \
  && sudo systemctl enable --now gm-prices.timer                # 全部查到價格才啟用；之後每天重查，有變才加一筆
```

**手動執行也一律經過這個 unit**，不要直接以 `seed-prices` 執行程式：連不到後台、讀不到資料的限制是 unit 給的，光有專屬的使用者並沒有。參數放在 `/run/gm-prices/`（只有 root 進得去）裡每次各自的檔，每天的排程（`gm-prices@daily`）讀不到也刪不掉它，函式結束時一定刪除。兩次執行撞在一起時，後到的會等前一個寫完，再從它寫好的價目表接著做。

函式只收 `--map`、`--from`、`--retire` 三種參數（值限英數與 `. _ - / =`）：它們會整行進 systemd 的 `EnvironmentFile`（systemd 會解讀引號與反斜線，換行能多寫出一行環境變數），`ExecStart` 再把 `$GM_PRICES_ARGS` 切成字，所以換行、空白、引號、反斜線、`$`、`--file` 及其他參數都直接拒絕、什麼都不寫。`--file` 只由 unit 自己指定，`seed-gm-prices` 也拒收第二個 `--file`（價格表只有那一個位置）。

`seed-prices` 要讀得到後台的 venv 與這個 checkout（SDK 是可編輯安裝），上層目錄要讓它走得進去；`gm-console.json` 是 `0600`，它讀不到。

| 情況 | 指令 |
| :--- | :--- |
| 換模型 | `gm_prices --map 新名字=OpenRouter的id` |
| 換了幾天才想到 | 上面再加 `--from 2026-12-20`：那天起沒有價格的日子，用今天查到的價格補上。已經有的價格不會改 |
| 查到的價格突然變成免費 | 先不採用，並以結束碼 1 回報。確定真的免費，就用同一個 id 再執行一次 `gm_prices --map 名字=OpenRouter的id` |
| 舊模型不用了 | `gm_prices --retire 舊名字`：不再查它，過去的用量照舊有價格。不退場的話，OpenRouter 哪天下架它，這支程式就會天天失敗 |

`--map` 過的模型都記在價目表的 `models`，**當天查不到價格也會記住**：每天的排程會繼續查，並以結束碼 1 回報，直到查到或 `--retire`。用量頁會列出還沒有價格的模型。

`gm-prices@.service` 同樣是 system unit。它只能寫價目表的目錄，讀不到 `<data>`、設定、日誌與備份，也連不到本機的任何埠（本機的 DNS 除外）；只收 JSON，每個回應最多 32 MiB、60 秒，不跟隨轉址。後台本身不連外。查不到時沿用原本的價格，結束碼是 1，用量頁的「最後確認」會停在上一次成功的日期。

### Tailscale Serve

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8790     # 只在 tailnet 內
tailscale serve status                                      # 8443 那一行要寫 (tailnet only)
tailscale funnel status                                     # 8443 不可以出現 Funnel on
```

**不要對這個埠開 Funnel。** 萬一開了，後台會拒絕每一個從 Funnel 進來的請求，並在日誌記 `WARNING: a request came through a public funnel`。

確認沒有對外：

```bash
ss -ltn | grep 8790                                         # 只有 127.0.0.1:8790
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8790/        # 403
```

再從不在 tailnet 的裝置打開網址，要連不上。

**必做：偽造身分的檢查。** 整個後台都建立在「Tailscale Serve 會丟掉用戶端自己帶的身分標頭」上，所以一定要在真的 Serve 上試一次。

要從**有標籤的節點**（`tag:…`）送。Serve 不替有標籤的節點填身分，才看得出它有沒有丟掉你帶的那一個。一般使用者的裝置驗不出來：不管有沒有丟掉，Serve 都會填上那台裝置自己的帳號，結果一定是 `403`。

```bash
U=https://server.example.ts.net:8443/                                  # 換成你的主機名
curl -s -o /dev/null -w '%{http_code}\n' -H 'Sec-Fetch-Site: none' -H 'Tailscale-User-Login: gm@example.com' $U   # 甲：帶名單上的帳號
curl -s -o /dev/null -w '%{http_code}\n' -H 'Sec-Fetch-Site: none' $U                                             # 乙：不帶
```

| 在哪裡執行 | 甲（偽造） | 乙（不帶） |
| :--- | :--- | :--- |
| 另一台有標籤的節點 | `403`：標頭有被丟掉。`200`：**可以偽造** | `403` |
| 伺服器主機自己，主機**有**標籤 | 同上，所以在主機上做一次就驗得到 | `403` |
| 伺服器主機自己，主機**沒有**標籤 | 驗不出來 | `200` 表示主機的擁有者在名單上：主機上任何程式都不必偽造就是 GM。替主機加上標籤再試 |

甲應該同時在日誌留下 `a request was refused: no_identity`（`journalctl -u gm-console -g refused`；同一種原因每分鐘最多一行）。不是這個代碼的 `403`（例如 `host`）是別的原因擋下的，不算通過。

只要任何一格拿到 `200`，立刻執行 `tailscale serve --https=8443 off`，不要使用後台。下一節的 ACL 若擋住了測試用的節點，會是連不上而不是 `403`，這時請在主機上做。

8443 只能掛後台。不要用 `--set-path` 在同一個埠加別的應用：同源的頁面可以替 GM 按任何按鈕。

#### 用 ACL 只讓 GM 連得到

後台會拒絕名單外的人，但他們仍佔得到連線。用 Tailscale 的存取規則把 8443 限給 GM，外人連 `403` 都拿不到（管理頁的 Access controls；主機的標籤與帳號換成你的）：

```json
"grants": [
  { "src": ["gm@example.com"], "dst": ["tag:seed-server"], "ip": ["tcp:8443"] },
  { "src": ["autogroup:member"], "dst": ["tag:seed-server"], "ip": ["tcp:443"] }
]
```

規則是「有寫才通」，所以預設那條「全部互通」要拿掉，並補上其他仍需要的連線（例如 SSH），否則會把自己關在外面。改完用上面的 `curl` 再試一次。

停用：

```bash
tailscale serve --https=8443 off
sudo systemctl disable --now gm-console
```

後台停掉時，已經放進 inbox 的指令仍會由伺服器執行。不想執行的，先在總覽或世界頁按「取消」。

## 誰進得來

每個請求依序檢查，任何一項不合都是同樣的 `403`，不說原因；日誌只記代碼，每種每分鐘最多一行：

1. 帶 `Tailscale-Funnel-Request` 的拒絕並記警告。
2. `Host` 要在 `allowed_hosts` 裡（防 DNS rebinding）。
3. 要有而且只有一個 `Tailscale-User-Login`，並在 `allowed_logins` 裡。有標籤的裝置沒有這個標頭，所以進不來。
4. `Sec-Fetch-Site` 要是 `same-origin`；只有 `GET /` 另外接受 `none`（網址列直接輸入）。

代理每次都會帶上身分，等同 cookie，所以別的網站可以誘導 GM 的瀏覽器送請求。寫入因此另外要 `Origin` 完全相符（含埠）、`X-GM-CSRF`，而且只收 JSON。

**同主機名、不同埠的公開網站**：瀏覽器把它當成同站（`same-site`），不是同源，所以一樣拒絕。它的 cookie 會一起送到後台，後台不讀、不記日誌，自己也不用任何 cookie。從那個網站點連結過來會看到 `403`，直接輸入網址即可。

### 已知的邊界

同一台主機上，**碰得到 `127.0.0.1:8790` 的程式都可以偽造身分標頭**，等於有了後台的全部能力：看資料、下指令，並用別人的名字留下稽核紀錄。差別在它原本有多少權限：

- **以伺服器的使用者執行、能寫檔的程式**：本來就能讀寫 `<data>`，沒有多得到什麼。
- **同一個使用者、但被限制不能寫檔的程式**（例如唯讀沙箱裡的代理程式）：會**多得到下指令的能力**。這種程式不能讓它連到 loopback。
- **主機上的其他使用者**：本來讀不到 `<data>`，會多得到全部。所以這台主機不能有不信任的使用者，也不要讓容器用主機網路（`network_mode: host`）。

之後要縮小這個邊界，可以改用 Unix socket（`tailscale serve` 支援 `unix:/路徑`），並以 `SO_PEERCRED` 只收 tailscaled 的連線（uid 0）。這樣三種都擋得掉。這一版沒有做。

## 隱私

- 頁面上沒有行動原文、敘事、客服對話、外觀描述與 NPC 記憶。
- 要看某位玩家的回合內容，得按「查看內容」並填理由。只給最近 `content_turns` 個回合，不能搜尋、不能匯出。請求帶玩家頁的角色標記（`character`），後台讀原文前後各比一次。角色變更時回 `409 character_changed`，不回原文；升退版後舊頁送不出時請重新整理。
- Discord ID 預設遮住，按了才向後台要。
- 以上兩種查看都先寫進稽核紀錄，寫不進去就不給看。
- **紀錄來源不用填理由，也不留稽核。** 所以來源目錄只能放 GM 本來就看得到的東西，例如玩家自己貼在公開頻道的回報、健康事件。客服對話、回合內容與任何從 `<data>` 匯出的檔案都不可以接進來。
- 名字與內容一律以純文字顯示，控制字元與雙向字元會寫成 `\u202e` 這種看得見的樣子。

## 動作的結果

原則：**你看到的角色、你按下去的角色、真的被動到的角色，是同一個；說「已取消」就一定沒有執行。**

每開一次對話框就有一個一次性編號。連點、重送，或後台中途重啟，同一個編號都只做一次。編號帶有產生的時間，超過一天才第一次送出的不收，要關掉對話框重開。

| 畫面 | 意思 |
| :--- | :--- |
| 伺服器回覆已完成 | 伺服器說做完了。後面若寫「沒有核對」，是伺服器版本太舊，沒有看指令是給哪一個角色的 |
| 沒有執行 | 伺服器在動手之前就拒絕（玩家的回合還在進行、沒有角色、沒有這個區域或玩家、角色已經換過、指令過期或是給上一次啟動的），或指令沒有送出 |
| 沒有完成 | 只做了一部分（`delete_incomplete`、`reset_incomplete`）。伺服器會自己接著做；一直沒有完成時，處理日誌指出的問題後再執行一次 |
| 結果未知 | 30 秒內沒有回覆（刪除與重置是 5 分鐘），或伺服器回報了其他錯誤。後者可能做到一半才出錯，要先看現在的狀態 |
| 已取消 | 指令在伺服器取走之前收回了，確定沒有執行 |

- **重置與刪除只給現在這個伺服器、只在一分鐘內有效。** 送出前要先確認它有回答、也正在接收營運指令（`<data>/play/admin/server.json`：每次啟動一個新的識別，停機時移除）。指令帶著那個識別與期限；伺服器重新啟動過，或一分鐘內沒有開始做，就不會執行，畫面會說「確定沒有執行」。
- **重置、刪除與移區只對畫面上的那個角色有效。** 頁面開著的時候，如果那位玩家被別人重置、重新建立了角色（同名也算），或原本沒有角色而剛建立，指令會被拒絕，要重新整理再確認一次。伺服器在動手的前一刻也會再核對一次。
- **送出之後，「關閉」不是取消。** 對話框的內容會鎖住，按鈕變成「關閉（不會取消指令）」；關掉之後仍會追蹤到有結果為止，寫在頁面上方（連續問不到 10 次就停止，並說明）。真正的取消是「取消指令」，只有伺服器還沒取走時才會出現。
- **其他指令在伺服器沒在跑時**會留著，**下次啟動時執行**；還沒被取走之前，在對話框、總覽或世界頁都可以取消。
- **重置與刪除一次只做一個。** 伺服器會先等那位玩家的回合結束。
- 命令列的 `seed-server play admin reset` 與 `delete-actions` 不核對角色，但沒有伺服器在跑時會拒絕，除非加 `--when-started`（見 `server/README.md`「營運操作」）。

刪除行動資料不包含備份，備份要另外處理：見 `server/README.md`「營運端的資料義務」。

伺服器日誌出現 `queue blocked` 時，該檔無法從 `play/admin/inbox` 移至 `taken`，後面的指令也會等。先查日誌中的檔名、目錄權限、磁碟空間和檔案是否被占用；修好後伺服器會依原順序重試。同一檔持續阻塞只報一次。不再需要的後台指令可在仍排隊時取消；不要手動搬檔、跳過或重送。

## 稽核紀錄

`state` 目錄裡每月一個 `audit-YYYY-MM.jsonl`，只往後加；程式不會修改、輪替或刪除它。每行有時間、登入名稱、動作、玩家 id、理由與結果，不寫角色名與玩家內容。先寫紀錄再執行，寫不進去就不執行。

每一行同時印到 stderr，由 systemd 收進系統日誌（`journalctl -u gm-console -g audit`）。讀得到系統日誌的人（`adm`、`systemd-journal` 群組）因此看得到登入名稱與理由。能寫 `state` 目錄的人改得了檔案，改不了那一份；兩邊不一樣就表示檔案被動過。

`file` 是指令檔名，`print` 是指令內容的雜湊，用來認出重送的請求；`until` 是重置與刪除的期限。保存多久由部署決定，但最近兩個月的檔案要留著：後台靠它認出重送。

啟動先讀最新兩份月檔。新版命令列的指令和回覆以 `{"source":"cli",` 開頭，不必為它查舊帳；未標示的舊檔若還在排隊、執行或等待領取，仍會往前查，直到找到請求與結果或讀完。跨月未結案的請求及其後的紀錄也要保留。已收到回覆的「結果不明」有錯誤碼，不重記；只有未收到回覆的才繼續等。舊紀錄中的 NaN、正負無限大和溢位浮點數讀成 `null`，保留同一筆其他欄位，不改原檔；新紀錄禁止寫入非有限值。

常駐時，接到操作每天至多清理一次記憶體中超過 62 天、已結案且結果已寫入的項目；不刪稽核檔，不清仍在追蹤或待補寫的項目。重啟後可查範圍仍以讀回的月檔為準。

## 開發

```bash
python server/gm-console/tests/test_console_access.py        # 每個端點的身分、跨站、同站別的埠、主機名
python server/gm-console/tests/test_console_actions.py       # 每個動作，從 /play 端看結果
python server/gm-console/tests/test_console_pages.py         # 數字、隱私、替換中與損毀的檔案
python server/gm-console/tests/test_console_usage.py         # 尖峰與離峰、歷史價格、費用加總、價格更新工具
node --test server/gm-console/tests/format.test.js
python server/gm-console/dev/demo.py                         # 假資料加假的代理，用瀏覽器看（需要 openssl）
```

測試對真的 seed-server 跑（假的模型與 Discord），不連網路。新增端點要在 `test_console_access.py` 的 `CASES` 加一筆，否則測試失敗。
