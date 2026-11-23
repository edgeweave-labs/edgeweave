# EdgeWeave 設計

日期：2026-11-15　狀態（2026-11-17 更新）：P1 最小閉環與 P2 的 BorrowLink session／Message／stream binding（Wi-Fi 範圍）已實作；P3 第一塊真板（S3 電子紙節點 `epaper-1`）已上線 ai-quota 並實測深睡循環；工作台的 vibe 迴圈與「裝到裝置」已實作並驗收（倒數計時器）。2026-11-16 加上：ai-quota 全部額度顯示（用光沉底打 X、快重置 `!`）、vibe 每句話的處理狀態（工作台頁＋`weave vibe status`）、`weave usage`（和 app 同一份 snapshot）。2026-11-17 加上：Molt OTA 接通（Hub-push 傳輸＋裝置端 `ota::Session` 寫入，真機驗證 v0.0.1→v0.1.1 切槽重開機＋mark_valid；版號只認 GitHub release，不做 hub 託管）、ai-quota 九宮格（真品牌圖示＋黃 bar）。2026-11-24：Molt 救援演練已在真機（Metalio E-Ink 4）完成四個情境全過（正常更新、三種壞映像被拒、開不起來自動退回、從 factory 救回），結果見 docs/metalio-ota-drill.md。未完成：P4 第二塊板與 BLE、正式場常駐化收編、P6 接 esp32-bench、P7 聚合進階。階段定義見第 8 節。

## 1. 要做到什麼

owner 的兩句話：

1. 「讓我的 ESP32 們像 ESP-Mosaico 那樣」：說一句話就能做出功能、有模擬器、能在真機上反覆改。本來就想要一個通用轉換層。
2. 「用我之前那套連線機制（BorrowLink）做智慧聚合」：裝置之間共享各自的數據和接口，做更上層的功能協作。

Mosaico 是「一塊固定規格的板子＋板上跑 agent」。我們的條件相反：板子各不相同（S3 電子紙、C6 觸控 LCD、以後更多），但旁邊有一台很強的 主機。所以不照抄它的做法，只對齊它的體驗。

owner 2026-11-16 把核心再收斂成一句：**硬體、相容層、vibe app、聚合應用**。底下是雜的板子；相容層把差異收進能力契約與 BorrowLink；vibe 出來的功能是一個個小專案（app），可以發布、安裝、更新；聚合應用在最上層，透過能力池各取所需，不綁某一塊板子。接手的人先記住這個順序，不要把模擬器、單一 app 或單一塊板子誤當成平台本體。

## 2. 一句話的架構

**每個裝置把自己會的事登記成「能力」，全部匯進一個能力池；功能（app）只對能力池寫，不對某一塊板子寫。**

- 通用轉換層＝能力契約（`contract/capabilities.toml`）。板子不同只是「提供哪些能力、規格多少」不同。
- 智慧聚合＝能力池。app 要的螢幕、溫度、按鈕、麥克風可以來自不同裝置；主機上的服務（LLM、中文排版、語音）也是池子裡的能力。
- 模擬器＝一個假的裝置節點，提供同樣的能力，所以 app 完全不用改。
- 連線＝BorrowLink。借網路是它原本的用途，這裡把「借」擴大成借任何能力。

```
            說一句話（assistant／手機助理／電子紙的麥克風）
                            │
                     agent（在 主機）寫 app
                            │
   ┌────────────────────────▼─────────────────────────┐
   │ Hub（主機）                                       │
   │  app 執行器（Lua）  能力池目錄  綁定  權限  證據   │
   │  BorrowLink Host：訊息轉送（broker）、RPC 路由     │
   └──────┬──────────────┬──────────────┬─────────────┘
          │BorrowLink    │BorrowLink    │同一套介面
     S3 電子紙節點    C6 觸控節點     模擬節點／主機服務節點
     螢幕 按鈕 溫濕度  螢幕 觸控 IMU   （假板子、LLM、中文點陣化）
     麥克風 喇叭
```

## 3. 從既有決定延伸，不另起爐灶

這個設計直接沿用電子紙專案和 BorrowLink 已經做過的決定：

| 既有決定 | 在這裡的角色 |
| --- | --- |
| 電子紙 ADR-0014「裝置不呼叫 LLM，聰明的事在 host」 | 裝置是薄的能力提供者；agent 和 app 預設跑在 主機|
| ADR-0002「宣告式場景＋validator，驗不過整份拒絕」 | 螢幕能力的介面就是場景（`display.scene`），AI 產生的和手寫的走同一條驗證與渲染路徑 |
| ADR-0003「不用 LVGL，渲染是純函式」 | 同一份 C 渲染器編進裝置和模擬器，模擬畫面與真機逐像素相同 |
| ADR-0013「中文由 host 點陣化成 1 bpp 遮罩」 | 變成能力 `raster.text`，任何 app 都能借；提供者可以是 host 或裝置（裝置的備用字型編進韌體映像，離線也能顯示） |
| BorrowLink「純 C core、不配置 heap、caller 提供一切、協定文件是唯一事實來源」 | 連線層照用；本專案對線格式的任何需求都回到 BorrowLink repo 改，不在這裡另寫一份 |
| BorrowLink §13「v1 單跳、不自製 mesh」 | 聚合靠 Host 轉送，不做裝置對裝置的 mesh |
| Molt（OTA／救援）＋電子紙的 factory 分區 | 節點韌體的更新與救援，等同 Mosaico 的 Vibe Mode |

## 4. 四層

### 4.1 連線層：BorrowLink

現況要講清楚：BorrowLink 是 draft-2，repo 裡**只完成了位元組編解碼**（Beacon、frame、HELLO、ACCEPT）。session 狀態機、HTTP／Message profile、ESP-IDF GATT adapter 都還沒寫，也沒上過板。所以「用那套連線機制」包含把它做完，順序照它自己 PROTOCOL.md §16。

本專案需要它多兩件事（draft-2 還沒發布、沒有相容承諾；owner 2026-11-16 定案往 draft-3 提，改在 BorrowLink repo，先出提案稿給 owner 看，再改協定本體，不在本專案另寫第二份線格式）：

1. **Stream binding**：GATT 以外再定義一種承載方式（TCP／WebSocket，一個 frame 一則訊息），讓 Wi-Fi 上的裝置、模擬節點和 主機服務用同一套 session 與 profile。BLE GATT 仍是原生承載，手機當 Host 時用它。
2. **保留 topic 區段**：Message profile 的 16-bit topic 切出 0x0001–0x00FF 給聚合層的固定用途（見 4.2），其餘由各裝置的能力宣告分配。

三種共享剛好對應它的三個 profile：

| 共享什麼 | BorrowLink profile | 例子 |
| --- | --- | --- |
| 數據 | Message（訂閱／發布；`LATEST` 信箱給會睡覺的裝置） | 溫度、按鈕事件、電量 |
| 接口 | Message 上的請求／回覆（RPC） | 叫電子紙顯示一個場景、叫喇叭出聲 |
| 網路 | HTTP（原本的用途） | 沒有 Wi-Fi 設定的裝置借手機或 主機上網 |
| 串流（之後） | Opaque stream | 麥克風聲音 |

### 4.2 聚合層：能力池

- **能力宣告（manifest）**：每個節點連上後發布自己的清單：節點 id、類型、每個能力的種類（`display.scene`、`sense.temperature`、`input.button`、`audio.mic`…）、規格（寬高、調色盤、字級、取樣率）、數據點（topic、型別、單位）、可呼叫的方法、是否會睡覺。
- **目錄**：Hub 把所有清單合成一張表，就是能力池。可以用「種類＋規格條件＋位置標籤」查。
- **綁定**：app 宣告需要什麼（`needs`），安裝時由 Hub 對到實際能力。唯一符合就自動綁；多個符合才問（一次選好）。裝置離線時照備援順序改綁。
- **衍生能力**：app 自己也可以提供能力（例如把幾台裝置的溫濕度算成「舒適度」再發布回池子），上層功能就能一層一層疊上去。這是「聚合」真正的意思。
- **RPC 路由**：呼叫方發布到保留 topic，Hub 依目標節點轉送並填上驗證過的來源 id（BorrowLink 規定 Host 不信任 payload 自稱的來源），所以權限可以在 Hub 一處把關。
- **權限**：只分四類，各自「自動／先問我」：讀數據、控制輸出（燈、螢幕、喇叭）、麥克風與相機、借網路。
- **會睡覺的裝置**：指令放信箱，醒來時交付，用 BorrowLink 既有的 lease 與 queue policy，不另外發明。
- Payload 用 CBOR（BLE 的封包很小，JSON 太佔），編解碼由契約產生。

保留 topic：`0x0001` 能力宣告、`0x0002` RPC 請求、`0x0003` RPC 回覆、`0x0004` 目錄變動通知；`0x0100` 起為各能力的數據點。

### 4.3 能力契約（通用轉換層）

`contract/capabilities.toml` 是唯一的一份。由它產生：Lua API 與說明（給寫 app 的 agent 讀）、C 標頭與 CBOR 編解碼（給韌體）、topic 表、模擬器的介面。新增一種能力＝在這個檔案加一段，再實作驗證規則與提供者。

第一批能力（v0）：

| 能力 | 內容 |
| --- | --- |
| `display.scene` | 宣告式場景：文字、矩形、折線、1 bpp 遮罩、索引像素的圖片（`image`，1／2／4 bpp，螢幕要宣告 `max_image_bytes` 才收）。規格含寬高、調色盤（列舉，不是 RGB）、字級、元素上限、刷新特性（快／慢／只能整頁），選用的面板實拍色 `panel_rgb`（轉圖抖動的目標）；電子紙的選用欄位 `partial_max`（連續局部刷新幾次後整頁一次；省略或 0＝不支援局部）、`partial_clean`（true＝上一次是局部時，下一次醒來內容沒變也整頁一次洗掉殘色）、`partial_area_pct`（單次局部的面積上限，預設 50）、`partial_budget_pct`（局部累積面積到幾％就整頁）、`full_after_s`（多久沒整頁就整頁）、`clean_fast`（清殘影的整頁可用快速整頁）。`show` 的選用參數 `refresh`＝`auto`／`full`／`partial`：節點核心在一輪結束時拿新畫面比存檔的舊畫面，**沒變就不刷新、不重存**，改變的外框小就只刷那一塊；Hub 每天夜間（預設 03:00–05:00）對支援局部的螢幕送一次 `full` 洗掉局部刷新累積的偏色（見 `docs/sleep-cycle.md`） |
| `input.button`、`input.touch` | 事件：按下、放開、長按、點擊座標；`input.touch` 另有觸控校準 `calibration_get`／`calibration_set`／`calibration_reset`（軸的轉換 swap、flip_x、flip_y，節點自己存；touch-bar 的 SET → TOUCH 校準畫面用） |
| `sense.temperature`、`sense.humidity`、`sense.battery` | 數據點 |
| `actuator.led`、`audio.tone` | 簡單輸出 |
| `raster.text`、`ai.llm`、`net.http` | 主機提供的能力 |
| `photo.library` | 主機提供：照片（本機資料夾隨機不重複，或網路來源 Wikimedia Commons：選圖打分數、不存成相簿、斷網退回本機；`next` 的 `source`＝local｜web、`query`），依螢幕的尺寸、色盤、實拍色轉成 `image` 元素；範例見 `examples/photo-example` |
| `host.status` | 主機提供：主機現在的 CPU、記憶體、功耗、溫度與 Hub 已上線多久（讀 /proc 與 hwmon，唯讀） |
| `host.actions` | 主機提供：主機動作目錄。列出這台主機可以替觸控鍵做的事（鍵、中文標題、即時狀態）、執行其中一個；動作只能由主機設定檔定義（固定 argv、不經 shell），呼叫端只能傳 id（見 `SPEC-HOST-ACTIONS.md`） |
| `node.sleep` | 通用的「下次什麼時候再來」：方法的選用參數 `next_wake_seconds`（`display.scene.show` 已有）與 `hint`／`status`；節點據此決定睡多久（P3 真機） |
| `sys` | 時間、睡眠、記錄、小型 key-value |

之後才加：`audio.mic`／`audio.speaker`（串流）、`motion.imu`、`bus.i2c`／`bus.gpio`（外接模組，接 esp32-bench 的電氣層）、`ha.entity`／`ha.control`（Home Assistant 橋接，讀與控制分兩個能力；2026-11-23 起由 SPEC-E1002 C 塊先做：`sim/ha.py`、`sim/haexport.py`，設定見 `config/ha.example.toml`）。

### 4.4 App

- 一個 app 是 `app.toml`（需要哪些能力、放在哪裡跑）加 `main.lua`。
- **語言用 Lua 5.4**。理由：VM 很小，沒有 PSRAM 的 C3／C6 也跑得動；協程讓「等一秒再做下一步」可以照順序寫；容易關進沙箱；ESP-Claw 也用 Lua，寫法有參考。考慮過 JavaScript（agent 更熟、瀏覽器原生），但小晶片上太重。
- **放在哪裡跑是部署選項，不是寫法差異**：預設在 Hub 跑（裝置只當能力提供者）；要離線或要即時反應的，同一份 Lua 之後可以放到有餘裕的裝置上跑；在模擬器裡也是同一份。能這樣做是因為本機呼叫和遠端呼叫的 API 完全一樣。
- 跨螢幕的版面：SDK 附一個小的版面函式庫，app 描述「標題、數值、清單」，依螢幕規格產生場景；要精確控制的 app 也可以自己對每種規格出場景。

```lua
local weave = require "weave"
local screens = weave.need("screen")      -- app.toml 宣告：所有 display.scene
local temp = weave.need("temp")           -- 任一 sense.temperature

temp:on("value", function(c)
  for _, s in ipairs(screens) do
    s:show(weave.layout.big_number(s.spec, { title = "Temp", value = c, unit = "C" }))
  end
end)
```

### 4.5 兩條更新路：韌體 OTA 與 app 發布（不要混為一談）

owner 2026-11-16 定案：底層韌體可以 OTA 更新；vibe 出來的功能是一個個小專案（app），未來可以發布。這是兩條不同的路，寫入者、失敗後果、驗收證據都不一樣。把 app 更新講成「燒韌體」、或把韌體更新講成「裝 app」，都是跑歪。

| | 韌體 OTA | app 發布／安裝／更新 |
| --- | --- | --- |
| 更新什麼 | 節點韌體：連線、驅動、能力提供者、場景渲染器、（之後的）裝置端 runtime | `apps/<name>` 小專案：`app.toml`＋`main.lua`，預設在 Hub 執行 |
| 誰寫入 | 只由保留／救援機制寫入（Molt＋factory 分區），一律經過 `bin/weave`；不直接用 `esptool`／`idf.py flash`，不猜 flash 位址 | 由 Hub 安裝與啟動新版本；改完幾秒生效，不重開機、不寫板子的 flash 分區 |
| 寫壞的後果 | 可能開不了機，所以先有救援；失敗要停在舊版或回到 factory／救援，不能停在半套韌體 | app 不是韌體，寫壞不會弄壞板子；停掉該 app、切回上一版即可，其他 app 與節點照常 |
| 驗收證據 | 即時的節點 id＋新的 boot id＋能力宣告＋預期行為（例如從節點讀回畫面）；「上傳成功／重連成功」不算 | 即時的目標節點或模擬節點讀回（畫面、事件、trace）＋版號與 commit；「送出成功／agent 說完成」不算 |

韌體 OTA 的邊界：

- Molt 是唯一主人（見第 7 節）。2026-11-17 已拿到（`edgeweave-labs/molt` clone 在 `~/Projects/edgeweave-molt`；平台本身也已進 org）：封包用 BorrowLink session 分塊、寫入走 Molt（`ota::PushUpdate` 包 `ota::Session`：先判頭、判過才抹槽、factory 永不寫；分層見 4.6）、回滾守衛照 Molt `rollback_decision` 的流程體現（宣告＋顯示成功才 mark_valid，失敗睡回去由 bootloader 回滾）。沒有第二套格式。
- app 永遠不能改寫保留韌體與 factory 分區，也不能要求為了裝 app 去改分區表。
- 更新前先確認目標裝置身分與歸屬；中途斷線的結果記為「不確定」，重新查詢身分後再決定，不自動重做一次寫入（做法見 5.1 的 Gateway 歸屬與證據規則）。

app 發布契約（第一版）：

- **範圍**：可分享的封裝、先自用。一個 `apps/<name>` 資料夾就是一個可攜的發布單位，先在自己的 Hub 之間安裝；不先做公開點子中心或對外市集（見第 5 節）。
- **封裝內容**：`app.toml`、`main.lua`、`SPEC.md`，以及選用的 `fixtures/`、`design/`、`shots/`。不含 `.vibe/` 對話紀錄、不含金鑰與本機狀態、不含開發機絕對路徑；缺什麼能力就靠 `app.toml` 的 `needs` 宣告，不靠說明文字口頭約定。
- **版本**：發布的身分是 `app.toml` 的語意版號 `version`（既有 app 在第一次發布前補上）。改了 `needs`、契約或權限而不再相容就升主版號；相容地加功能升次版號；只修錯升修訂號。每一輪 vibe 對話仍是一個 git commit，發布紀錄同時記下版號與來源 commit；commit 是追溯與「回到上一版」的依據，不取代版號。現行 Hub 上線流程是以 commit 當版本鍵（`hub/deploysrc.py`），實作發布版號時對外顯示版號、內部仍解析到該版的 commit，兩者不要混用成兩個版本來源。
- **安裝前檢查**（第一版的閘門，缺一不裝，原因要用白話指明）：
  1. **能力相容**：`needs` 的每一項都能在當下能力池（含規格條件，如螢幕尺寸、調色盤）綁到；缺了就說缺哪個能力，不先裝了再說。
  2. **契約版本**：`app.toml` 用同名的 `contract_version`（整數）宣告它相容的契約版本，要與 Hub 的 `contract/capabilities.toml` 的 `contract_version` 相容；不相容就要求先升級 app 或契約，不靠執行時才發現欄位對不上。
  3. **權限宣告**：權限不另外手寫一份，由 `needs` 對契約推導（每種能力在契約裡已標明屬於 4.2 的哪一類：讀數據、控制輸出、麥克風與相機、借網路），安裝時把推導出的類別列明，照每類「自動／先問我」的設定決定要不要先問 owner；推導之外（未經 `needs` 取得）的存取在執行時直接拒絕。手寫一份會和 `needs` 漂移，不要做。
- **簽章先不做**：第一版只有自己人安裝，不做簽章與公開來源信任。之後若要給別人裝，先補來源信任與簽章的決定，再開放，不要默默把自用封裝當成可公開散布的格式。
- **更新與退回**：更新＝安裝同一個 app 的較新版號並重新走一次上面的檢查與綁定；退回＝裝回舊版號（內容取自該版的 commit），產生一筆新的異動紀錄，不改寫歷史。
- **app 放到裝置上跑（P7）還未定**：同一份 Lua 之後送上裝置執行的方式、記憶體預算、離線時的更新與退回，都要在 P7 實測後才寫進契約；在那之前不承諾裝置端發布格式，也不要為了它先改 Hub 版的封裝。

### 4.6 韌體分層與外部函式庫的規矩（owner 2026-11-19）

EdgeWeave 自己的程式只做「edgeweave 專屬的語意」；通用的東西住在兩個外部函式庫，各有各的 repo、測試與規矩。**依賴只能由上往下，外部函式庫不認識 edgeweave。**

```
 ┌─ 主機（Hub 端，edgeweave）─────────────────────────────────────────────────────┐
 │  Hub／CLI／app：hub/、cli/、apps/        ← 能力語意在 contract/capabilities.toml │
 │      │ 用                                    （sys.firmware、sys.log 的方法、型別） │
 │      ▼                                                                          │
 │  link/（BorrowLink 的 Python 實作，照 deps/borrowlink 的 PROTOCOL.md 與 golden vector）│
 └──────┬──────────────────────────────────────────────────────────────────────────┘
        │ BorrowLink 線格式（TCP stream binding／BLE GATT），語意不在這一層
 ┌──────┴─ 裝置端（edgeweave）───────────────────────────────────────────────────┐
 │  板子層 firmware/idf/<板子>/   腳位、分區表、驅動、各板子的差異                 │
 │      │ ew_compat_init()、ew_compat_attach(&plat)                                │
 │      ▼                                                                          │
 │  兼容層 firmware/idf/common/ew_compat/   只把 node_core 的 hook 接到 Molt API    │
 │      │ 實作 node_platform 函式表                │ 呼叫 Molt 公開 API              │
 │      ▼                                          │                               │
 │  node_core firmware/node_core   可攜核心：        │                               │
 │  宣告、RPC（含 sys.firmware／sys.log 協定面）、    │                               │
 │  認證、睡眠循環；不認識 Molt                      │                               │
 │      │ 用 bl_driver（連線層）                    │                               │
 └──────┼──────────────────────────────────────────┼───────────────────────────────┘
        ▼                                          ▼
 ┌────────────────────────────┐        ┌─────────────────────────────────────────┐
 │ BorrowLink（deps/borrowlink）│        │ Molt（deps/molt）                        │
 │ 傳輸與編解碼：session、frame、│        │ OTA 的所有實作＋其他可重用的裝置能力       │
 │ Message profile、stream      │        │ （遠端 log 環形緩衝與 ESP_LOG 掛勾）       │
 │ binding、BLE GATT 承載        │        │ 通用，不認識 edgeweave                    │
 └────────────────────────────┘        └─────────────────────────────────────────┘
        （兩個函式庫彼此不認識，也都不認識上面任何一層）
```

Linux 平台層 `firmware/host` 和兼容層同一層：它也是 node_core 的 platform 實作，允許 include Molt 的純 C 部分來測試。

#### 各層與外部函式庫

| | 負責 | 不准 | 怎麼改 |
| --- | --- | --- | --- |
| **Molt** | OTA 的所有細節：分槽判斷、判頭、抹槽、寫入、驗證、切換開機分區、回滾與 mark valid、推送式更新的拒絕條件（`ota::PushUpdate`）；以及之後其他可重用的裝置能力。遠端 log 的環形緩衝（`molt/logring.h`）與 `esp_log_set_vprintf` 掛勾（`molt/remote_log.hpp`）也在這裡 | 認識 edgeweave：node_core、BorrowLink、Hub、能力名稱、板子名稱、edgeweave 的標頭或序列化格式；API 預留沒人用的參數或擴充點 | 在它自己的 repo（本機 `~/Projects/edgeweave-molt`，上游 `edgeweave-labs/molt`）小步 commit。純邏輯盡量是 host 能跑的純 C／C++，要附 Molt 自己的主機測試（`tests/host/run.sh`），IDF 才編得過的部分要過 `examples/component-smoke`，README 同步更新。完成後 edgeweave 只更新 `deps/molt` 的子模組指標，不複製程式碼 |
| **BorrowLink** | 傳輸與編解碼：session（HELLO／ACCEPT／seq／RESET）、frame、Message profile、stream binding、BLE GATT 承載，以及通用的傳輸功能（例如通用的大資料分段、流量控制） | 認識 edgeweave 的能力、Hub、板子、Molt；認識 OTA 或 log 的語意（chunk 是韌體、log 的序號都是語意，不是傳輸） | 只在上游 repo（本機 `~/Projects/edgeweave-borrowlink`）改。線格式只在上游的 `docs/PROTOCOL.md` 定義，改線格式要附 golden vector 測試；edgeweave 這邊的 Python 實作（`link/`）與 C driver 都用同一組 golden vector 驗。完成後 edgeweave 只更新 `deps/borrowlink` 子模組指標。不需要動就不要動 |
| **兼容層** `ew_compat` | 把 node_core 的 hook（`ota_begin／write／finish／abort／info／mark_valid`、`restart`、`log_tail`）對到 Molt API，一個 hook 一個呼叫；開機時裝上 Molt 的 log 掛勾 | 寫任何 OTA 或 log 的邏輯；直接呼叫 `esp_ota_*`、`esp_partition_*` 或 ESP-IDF 裡同類的 API；多一層判斷、重試、狀態 | 在 edgeweave repo；只動對應關係，邏輯一律回去改 Molt |
| **板子層** | 腳位、分區表（`partitions.csv`）、驅動、各板子的差異設定 | 碰 OTA、碰 Molt、設定 `plat.ota_*`／`plat.log_tail`、呼叫 `esp_ota_*` 或 `ota::`／`remote_log::`；板子只呼叫兼容層兩個函式 | 在 edgeweave repo；`board-bringup` 技能的規矩 |
| **node_core** | 可攜核心：用 BorrowLink 的 bl_driver 收發，做認證、能力宣告、RPC 協定面（`sys.firmware`、`sys.log` 的編解碼）、display.scene、睡眠循環 | 認識 Molt：不 include Molt 標頭、不用 `ota::`／`molt_`／`remote_log::`；環形緩衝、檔案寫入等實作不放這裡；自己定義線格式 | 在 edgeweave repo；契約只在 `contract/capabilities.toml` |
| **Hub／CLI** | 能力池、RPC 路由、權限、版本比對與韌體推送的**語意**（哪塊板子收哪個映像、chunk 多大、逾時、續傳、log 的游標）、`bin/weave` | 把語意塞進 BorrowLink 或 Molt | 在 edgeweave repo |

**判斷規則：新功能的通用部分進對應的外部函式庫，edgeweave 專屬的語意留在 edgeweave。** 做一個新功能時依序問：
1. 它的演算法、狀態與 ESP-IDF 呼叫，換一個專案也用得上嗎？是 → 寫進 **Molt**（裝置端）。
2. 它是傳輸或編解碼的通用能力（換一種上層協定也要）嗎？是 → 寫進 **BorrowLink**（上游 repo、改 `docs/PROTOCOL.md`、附 golden vector）。
3. 它的名字、欄位、序號、版本比對、哪塊板子要什麼，是 edgeweave 才有的意思嗎？是 → 留在 edgeweave：契約寫在 `contract/capabilities.toml`，協定面在 node_core，Hub 端語意在 `hub/`。node_core 需要通用部分時，只在 `node_platform` 加一個 hook（型別用 node_core 自己的，不引入外部函式庫）。
4. 兼容層加一行 hook ↔ Molt API 的對應；板子層不動。

遠端 log 照這個分法：環形緩衝、序號、溢位、色碼清理、`esp_log_set_vprintf` 掛勾在 Molt；`sys.log.tail` 的 RPC 編解碼在 node_core；游標與 `weave device log` 在 Hub／CLI；`log_tail` hook 對 `remote_log::read` 在兼容層；板子只在 `app_main` 最前面呼叫 `ew_compat_init()`。環形緩衝放在重開機和深睡都不清的 RTC 記憶體（Molt 的 `remote_log::install_persistent`，記憶體由兼容層宣告），重開機後還讀得到上一次開機的尾巴，開機分隔行帶開機次數與原因；開機原因與次數經 `boot_info` hook 進 `node.sleep` 的 `woke`（選用欄位 `reset`、`boot`）。OTA 也一樣：寫槽與驗證全在 Molt 的 `ota::Session`／`ota::PushUpdate`，chunk 大小與續傳在 Hub，兼容層轉接，板子的差異只有 `partitions.csv`。BLE 上傳大映像沒有動 BorrowLink：chunk 切多大是語意層的選擇（依對方 HELLO 的 max_rx 決定），frame 切分本來就是 BorrowLink session 的事。

這些規則由 `tests/test_firmware_layers.py` 用原始碼守衛釘住（板子層與兼容層不准出現 `esp_ota_*`、Molt 與 BorrowLink 的原始碼不准出現 edgeweave／node_core／weave／Hub／能力名稱、node_core 不准出現 Molt、本節必須存在）；守衛失敗代表有人把東西放錯層，不是守衛太嚴。已知的歷史例外：BorrowLink 的 `docs/`、`examples/`、`tests/interop` 本來就提到 EdgeWeave（它們是示範與互通測試，不是函式庫本體），守衛只掃函式庫本體（`include/`、`src/`、`profiles/`、`adapters/`）。

## 5. Mosaico 的每一項，對到我們怎麼做

| Mosaico | EdgeWeave | 差別 |
| --- | --- | --- |
| ChatCoding（板上的 ESP-Claw agent 寫 Lua） | 對 assistant／手機助理／電子紙的麥克風說一句話，主機上的 agent 寫 app | agent 不放在板子上，便宜的晶片也能用 |
| VibeCoding 工作區（CLI、agent 指引、MCP） | 這個 repo＋`weave` 指令＋MCP server | 一樣 |
| 模擬器 | 模擬節點：同一份渲染器，無畫面模式輸出 PNG 與事件紀錄給 agent 自己看；之後接 esp32-bench 的 3D 桌面 | 多了多裝置一起模擬 |
| 擴充模組（熱插拔） | 「借」別的裝置的能力；外接感測器走 `bus.*`＋Lua 驅動 | 沒有實體插槽，用聚合代替 |
| 多台裝置一起用 | 能力聚合：能力池；一個 app 同時借多台雜板的能力，各取所需（經 BorrowLink，見 4.1／4.2） | 板子不必同規格，能力對得上就能綁 |
| Vibe Mode（保留韌體、救不死） | Molt＋factory 分區；而且 app 不是韌體，寫壞 app 不會弄壞板子 | 更安全 |
| ESP-Iris Gateway（連線、操作紀錄、證據） | Hub | 一樣 |
| 點子中心 | Hub 網頁上的 app 清單，一鍵裝到符合的裝置；app 是可攜的發布單位，未來可以發布出去給別的 Hub 安裝（契約見 4.5） | 第一版只自用：自己的 Hub 之間安裝，不做公開市集；要對外開放，先補來源信任與簽章的決定 |
| Matter | Home Assistant 橋接（之後） | 已經有 HA |

## 5.1 Mosaico Vibe 實際上是怎麼做到 vibe coding 的（讀完它的 repo 後整理）

它沒有魔法，是把「agent 容易做錯的地方」一個一個用工具和規則堵起來。照抄這些做法：

| 它的做法 | 為什麼有效 | 我們怎麼做 |
| --- | --- | --- |
| **唯一入口**：所有事都經過 `mosaico.py`，明文禁止 agent 直接用 `idf.py flash`、`esptool` | agent 不會自己猜 flash 位址、繞過相容性檢查 | 一切經過 `bin/weave`；真機階段禁止直接用 esptool／idf.py flash |
| **三個回饋圈，順序固定**：設計確認（先出一張目標尺寸的畫面給人看，確認前不寫程式）→ 模擬器驗證（跑的是和裝置同一份程式，不是另做的展示品）→ 真機驗證 | 便宜的錯在便宜的地方抓到；人只在「長什麼樣」這件事上被問 | `weave mock`（只畫場景）→ `weave demo／app run`（模擬節點）→ 真機；畫面確認用手機助理的卡片 |
| **證據規則**：驗收要「即時的裝置身分＋開機編號＋預期行為」，快取的狀態不算；截圖要從裝置讀回，不能截網頁；「上傳成功、重連成功都不等於驗收」 | 擋掉「看起來成功」的假回報 | 每個節點有 node id 和每次開機都會變的 boot id；`weave shot --json` 回傳身分、boot id、像素雜湊；模擬的結果不得當成真機結果 |
| **Gateway 管裝置歸屬**：一台裝置同時只屬於一個工作階段，要用就 claim，別人要就走接管流程；每個寫入動作有 operation id，斷線結果記為「不確定」，不自動重做 | 多個 agent 同時動同一塊板子不會互相踩 | Hub 的操作紀錄與裝置認領（P3，因為我們有很多 agent 會同時用） |
| **鷹架**：`project init` 從範本產生分層清楚的專案（可攜的邏輯／host 轉接／板子策略分開），拒絕覆蓋、有 `--dry-run` | agent 從對的結構開始，不用自己發明 | `weave app new`，同樣拒絕覆蓋、有 `--dry-run` |
| **依任務載入的技能**（`.agents/skills/`：UI、模擬、裝置操作、環境安裝、低雜訊建置），彼此獨立；根目錄和 `projects/` 各有一份 `AGENTS.md` | 規則只在需要時進 context | `.agents/skills/` 跟著指令一起交付（P1 先有寫 app 的一份） |
| **低雜訊建置**：完整 log 存檔，只把失敗的重點回給 agent；log 依時間／關鍵字限量讀；截圖只在需要時拍 | 省 token，agent 不被幾千行輸出淹沒 | 指令預設只印摘要，完整輸出寫檔；`--json` 給 agent |
| **`doctor`、固定版本**（IDF 鎖到某個 commit、工具鏈版本寫死） | 環境問題和程式問題分得開 | `weave doctor`；Lua、BorrowLink、IDF 都固定版本 |
| **保留韌體契約**：app 不能改分區前段，更新只由保留韌體寫入 | 再怎麼亂寫都救得回來 | Molt＋factory 分區；而且我們的 app 根本不是韌體 |
| **共用 MCP 設定**（元件庫、官方範例查詢），repo 裡直接附 `.mcp.json` | agent 查得到正確的元件和文件 | 真機階段附上同樣兩個 Espressif MCP |

和它不同的一點：它每次改 app 都要「編譯→打包→更新→重開機→重新驗證身分」，所以需要那麼重的 Gateway 和更新規則。我們的 app 是送到 Hub 的 Lua，改完幾秒內生效、不重開機，重的那套只在更新節點韌體時才用到。

## 6. 不做什麼

- 不在板子上放 agent、不讓裝置直接呼叫 LLM。
- 不自己發明語言、VM、mesh、UI 工具包。
- 純感測器／開關這類沒有畫面的節點，用 ESPHome 接 Home Assistant 就好，不重做一套；之後用 HA 橋接把它們的數據帶進能力池。
- 不取代現有的電子紙產品韌體。它之後加一個「節點元件」把能力掛進池子，原本的功能照舊。
- 模擬器先做到能力層級（app 邏輯與畫面），不先追 QEMU 跑整顆韌體。

## 7. 專案怎麼切

```
contract/     能力契約（唯一事實來源）＋產生器
deps/borrowlink  連線層（submodule，固定版本；線格式只在那邊改）
link/         BorrowLink 的 Host 端實作（stream binding、session、Message profile）
hub/          broker、目錄、RPC 路由、綁定、權限、app 執行器、證據
scene/        場景型別、validator、渲染器（C，裝置與模擬器共用）
runtime/      weave-rt：Lua VM＋weave API（Linux 版先做，之後 ESP-IDF 元件、wasm）
sim/          模擬節點（由 boards/*.toml 產生假板子）
boards/       板子描述：晶片、提供哪些能力、規格、來源
firmware/     節點韌體（ESP-IDF，P3 起）；分層見 4.6：板子層 firmware/idf/<板子>、兼容層 firmware/idf/common/ew_compat、可攜核心 firmware/node_core
apps/         vibe 出來的 app
bin/weave     唯一的操作入口（人和 agent 都用它）
```

一件事一個主人：線格式在 BorrowLink、能力定義在 `contract/`、板子資料在 `boards/`（腳位沿用 esp32-bench 核對過的資料，不重抄不猜）、更新在 Molt。

## 8. 階段

| 階段 | 內容 | 需要硬體 | 完成的樣子 |
| --- | --- | --- | --- |
| P1 最小閉環 | 契約 v0、Hub（broker／目錄／RPC／綁定）、場景渲染器、Lua 執行器、兩塊假板子（電子紙 200×200 四色、C6 LCD 240×284 彩色觸控）、`weave` 指令、示範 app | 不用 | 一個指令跑起來：一份 app 同時在兩塊不同的假螢幕上顯示另一個節點的溫度，按假按鈕換頁，輸出兩張 PNG |
| P2 BorrowLink 補完 | 在 BorrowLink repo 做 session 狀態機、Message profile、stream binding（純 C、host 測試）；C 端與 Hub 互通測試 | 不用 | C 節點和 Python Hub 用同一份測試向量互通 |
| P3 第一塊真板 | 節點韌體（Wi-Fi、stream binding、Molt 更新、救援），能力：螢幕、按鈕、溫濕度；真機證據（讀回 framebuffer） | 要 | P1 的示範 app 不改一行，在真板上顯示 |
| P4 第二塊不同的板＋BLE | C6（RISC-V、LCD、觸控）；BorrowLink GATT adapter；手機助理當外出時的 Host | 要 | 兩塊真板＋一個 app；出門時裝置借手機上網 |
| P5 說一句話 | MCP server、assistant／手機助理入口、app 清單頁、權限四類開關 | — | 對助理說「電子紙顯示明天天氣」，幾分鐘後真的出現 |
| P6 模擬器升級 | 瀏覽器模擬（wasm）、接進 esp32-bench 的 3D 桌面與電氣層、`bus.*`＋Lua 驅動 | — | 在工作桌上接線、跑的是真的 app |
| P7 聚合進階 | 衍生能力、HA 橋接、聲音串流、app 放到裝置上跑 | — | 「客廳舒適度」這種由多台裝置算出來的能力 |

## 9. 風險與還沒確定的事

- BorrowLink 的 BLE 部分從沒上過板：連線參數、耗電、手機背景限制都要實測（它自己的 §15.2 也這樣寫）。所以 P1–P3 先走 Wi-Fi 的 stream binding，BLE 排在 P4。
- Molt 已拿到（2026-11-17 owner 重授權 GitHub，`gh` 恢復有效；`edgeweave-labs/molt` 已 clone）。
- C6 那塊板的舊專案目錄是空的（之前的檔案已遺失），P4 的驅動要重寫。
- 會睡覺的電子紙和「即時互動」衝突：互動型 app 綁到它時只能用信箱模式，Hub 要在綁定時講清楚。
- Lua 放到裝置上跑（P7）時的記憶體預算要實測，在那之前不承諾。
