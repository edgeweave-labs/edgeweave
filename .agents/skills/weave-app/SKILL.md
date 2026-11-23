---
name: weave-app
description: 寫、改、驗證 EdgeWeave app（工作區 apps/<name>/ 的 app.toml＋main.lua；平台 repo 的範例在 examples/）時使用。照「設計確認 → 模擬驗證 →（真機，P3 才有）」三步做；所有操作只經過 bin/weave。
---

# 寫 EdgeWeave app

app 只對**能力**寫，不對某一塊板子寫。同一份 app 要能在電子紙、C6 彩色螢幕、以後任何板子和模擬器上不改一行就跑。
所有操作只經過 `bin/weave`（唯一入口）；輸出預設只有幾行摘要，完整內容在 `out/logs/`，要機器可讀就加 `--json`。
指令輸出的長 log 不要整份讀，用 `grep` 依關鍵字找（例如 `grep app_error out/trace.jsonl`）。

## vibe 模式（工作台裡的「說一句話做出功能」）

提示詞開頭寫著「小專案：<名稱>/」、環境變數有 `WEAVE_VIBE_APP` 時，你就在這個模式。使用者只說想要什麼、只看結果；
寫程式、跑模擬、看圖、修錯全部是你的事，而且要自己做到「看過讀回的畫面、確認對了」才結束。

**你的範圍（工具層面就是這樣，不是客氣）**：只能寫 `<名稱>/` 裡的檔案（工作區裡自己那個資料夾，它是自己的 git repo；`.git/` 和 `.vibe/` 不能碰，版本由工作台 commit）；只能執行 `bin/weave` 的
`mock`、`shot`、`press`、`set`、`pool`、`doctor`、`vibe`、`icon` 子指令，一次一個指令，不能串接、不能重新導向、不能用 `$`、反引號；
圖檔（`-o`）只能放 `out/vibe/<名稱>/` 或 `<名稱>/`；不能碰 `hub/`、`contract/`、`scene/`、`workbench/` 等平台檔案，不能上網、不能 git。
圖示要從 assets 的真圖用 `bin/weave icon <名稱>/assets/<檔>.svg [-o out/vibe/<名稱>/預覽.png]` 轉成 16x16 點陣（印出一行 `名稱 = "<64 hex>",`，不用上網），不要手畫。
找檔案用 Glob／Grep、看檔案用 Read（不要用 `ls`、`cat`、`&&`、`;`，會被擋）。被擋下時不要找旁門，換成合規的做法；做不到的事照下面「平台做不到」處理。
模擬場已經替你開好（環境變數指到它），`press`、`set`、`shot`、`pool` 直接用，不要加 `--hub-file`。`<名稱>/` 的 app.toml 和 main.lua 已經有範本（既有的小專案則是原本的內容）。

### 流程

**1. 先判斷要不要做設計確認**
- 只是明確的小修改（改顏色、字大小、文字、間距、標題）→ 跳過，直接做第 2 步。
- 畫面長什麼樣還沒定（新功能、版面大改、有歧義）→ 先做設計確認，**確認前不寫 app**。

**2. 設計確認（出圖）**
1. 看「目標裝置」那行（提示詞給了每塊螢幕的節點名、尺寸、顏色、刷新方式）和 `boards/*.toml`、`build/gen/api.md` 的「場景」。
2. 想 2–3 個不同的設計（版面或重點不同，不是只改顏色）。每個設計、每種螢幕各寫一份場景 JSON 到 `<名稱>/design/`，
   再 `bin/weave mock <板子id> <名稱>/design/a-epaper.json -o out/vibe/<名稱>/a-epaper.png`。
   中文用 `raster_text` 捷徑（見下面第 1 節）。**被拒絕就改到通過**，圖不出來不能交。
3. 用 Read 看每一張 PNG，自己先挑掉明顯不行的（切字、擠在一起、顏色超出該螢幕的色盤）。
4. 交給使用者：
   `bin/weave vibe designs --option "名稱" "一句說明" out/vibe/<名稱>/a-epaper.png,out/vibe/<名稱>/a-c6.png --option "名稱二" "說明" …`
   （每個 `--option` 後面接三個東西：標題、說明、圖檔；同一個設計的多張圖用逗號隔開，電子紙和 C6 各一張）。
   同時 `bin/weave vibe title "顯示名稱"` 給小專案一個白話的中文名字（第一次才需要）。
5. **交出之後這一輪就結束**（回一句話就好，不要繼續寫程式）。使用者點選或打字後，會在同一個對話裡告訴你選了哪個、或要怎麼改。
- 需求有歧義、而不是版面問題時，用 `bin/weave vibe choice "問題" --option 選項一 --option 選項二` 給可以直接點的選項，然後同樣結束這一輪。不要叫人打字回答。

**3. 寫**
- `app.toml`：**`id` 一定要等於資料夾名稱（不要改）**；`summary` 寫一句白話（使用者看得到）；`tags`；需要的能力用 `[needs.<名字>]`（螢幕用 `count = "all"`）。
  要中文就加選用的 `raster.text`；要日期時間就加選用的 `host.status`（見下面「日期與時間」）。
- `main.lua`：照下面「寫法規則」和 `examples/comfort/main.lua`、`examples/photo-example/main.lua` 的寫法（平台 repo 裡的範例，唯讀）。**排版用 `weave.layout`，數字、文字、顏色放進它回傳的場景之前先確認螢幕放得下**。
- layout 函式回傳的是普通的 Lua 表格（`{background=…, elements={…}}`），可以自己改：換某個元素的 `color`（只能用該螢幕 `spec.palette` 有的名字，先檢查）、加一個元素（例如多一行 `text`）。
  `big_number` 的 `value` 如果是數字會被格式化成一位小數（12 變 "12.0"）；要整數就傳字串（`tostring(math.floor(n))`）。想多一行小字可以用 `footer`，或自己加一個 `text` 元素。
- 一次寫完整個 app，再去驗證；不要寫一半就停。

**4. 模擬驗證（自己看圖、自己修）**
1. 跑 `bin/weave vibe check`。它會重新啟動你的小專案、等它畫完、從**每個螢幕節點即時讀回**畫面存成 PNG（路徑印在輸出裡），並列出被拒絕的畫面、app 的錯誤。結束碼 0＝工作台判定通過。
2. **用 Read 看輸出裡每一張 PNG**，對照使用者說的話：該有的字有沒有、顏色對不對、有沒有切字／擠在一起／空白。通過不等於對——結束碼 0 只代表沒被拒絕、沒出錯。
3. 被拒絕時輸出會附輪廓圖（紅框是出錯的元素）和「第幾個元素、違反哪一條」，照它修；不要憑感覺改。
4. 互動的小專案（按鈕、觸控、感測值）：`bin/weave press <節點> <按鈕>`、`bin/weave set <節點> <能力id> <值>` 之後，`bin/weave vibe check --no-restart` 再讀回一次，看畫面有沒有照預期變。
5. 一直修到通過而且畫面對為止。同一個問題改了三次還不行，就停下來告訴使用者卡在哪（不要硬湊）。
- **工作台會在你結束後自己再讀回一次畫面判定**（不採信你說的「完成」）；沒通過會把原因交回給你修（最多兩次）。所以結束前一定要自己跑過 `vibe check` 並看過圖。

**5. 回報**：一兩句白話繁體中文告訴使用者做了什麼、畫面長什麼樣、哪裡可以再調。不貼程式碼、不貼指令輸出。

### 平台做不到的事（不要自己去改平台）
需要平台還沒有的東西（例如聲音輸出、某種感測器、新的版面函式、新的能力）時：先確認真的沒有（`bin/weave pool` 看能力池、`build/gen/api.md` 看契約），
然後 `bin/weave vibe needs "平台要先支援什麼，一句話" --why "目前為什麼做不到"`，再用一兩句白話跟使用者說明：做不到、為什麼、需要平台先做什麼。
然後結束這一輪；這時不要改任何檔案去「假裝做到」。

### 日期與時間
沙箱沒有 `os.time`，`weave.now()` 只是單調時鐘（算「過了多久」），沒有日期。**今天幾月幾日**的唯一來源是 `host.status` 能力的 `read()`：
回傳的 `now`（epoch 秒）和 `utc_offset_minutes`。app.toml 加：

```toml
[needs.clock]
kind     = "host.status"
count    = "one"
```

main.lua 用它算「今天是第幾天」（civil 日數，公式是通用的）：

```lua
local clock = weave.need("clock")
local function days_from_civil(y, m, d)           -- 西元 y-m-d 距 1970-01-01 的天數
  if m <= 2 then y = y - 1 end
  local era = (y >= 0 and y or y - 399) // 400
  local yoe = y - era * 400
  local doy = (153 * (m + (m > 2 and -3 or 9)) + 2) // 5 + d - 1
  local doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
  return era * 146097 + doe - 719468
end
local function today()                            -- 回傳「今天」距 1970-01-01 的天數（本地時區）；讀不到回 nil
  local r = clock:read()
  if not r.now then weave.log("讀不到日期") return nil end
  return (r.now + r.utc_offset_minutes * 60) // 86400
end
-- 離 2027-01-01 還有幾天：days_from_civil(2027, 1, 1) - today()
```

目標日期放在 `app.toml` 的 `[settings]`（例如 `target_date = "2027-01-01"`，main.lua 用 `weave.settings.target_date` 讀），不要寫死在程式裡。
日期會變，所以用 `weave.every(60, fn)` 定時重算，**內容沒變就不要 `show`**（電子紙每次刷新都耗電）。
工作台的模擬場的 `host.status` 用的是固定的假數字，但 `now` 是真的現在。

### 寫法規則（最常見的坑）
- 螢幕數量、尺寸、色盤不要寫死：從 `weave.need("screen")` 拿到的每個物件的 `.spec` 讀；電子紙只有白黑紅黃，C6 有更多顏色，同一份 app 兩種都要能畫。
- 文字只能含 ASCII 0x20–0x7E；中文一律向 `raster.text` 要遮罩（選用能力，沒有就退回英文），遮罩放進 `mask` 元素。
- 元素數量、遮罩大小都有上限（`spec.max_elements`、`spec.max_mask_bytes`），超過整份被拒絕；`weave.layout` 會幫你守著。
- 呼叫方法一定檢查 `res.ok`，失敗用 `weave.log` 寫下 `res.error`。
- main.lua 結束、沒有任何 `weave.every`／`on` 回呼時 app 就結束了（狀態顯示「已停止」）；畫完一次就結束的 app 是合法的，但要定時更新或回應按鈕就要留著回呼。
- 不要在 main.lua 出現節點名稱（epaper、c6）、板子 id、寬高數字。
- 圖片（照片、大圖）用 `image` 元素，不要拿 1 bpp 遮罩拼：只有 `spec.max_image_bytes` 有值的螢幕才收（`weave.need` 拿到的螢幕物件 `.spec.max_image_bytes`，沒有就略過那個螢幕）。
  像素是 `spec.palette` 的索引（`bpp` 1、2、4），照片要先轉成該螢幕的色盤：app 向 `photo.library` 要（`photos:next(w, h, palette, panel_rgb, "cover", "fs")`，見 `examples/photo-example`）；
  設計稿用 `bin/weave image <檔> --node <節點>` 轉成場景 JSON 再 `weave mock`。app 不碰檔案系統，照片資料夾在主機那一側設定（`EDGEWEAVE_PHOTOS_DIR`）。
  網路照片：`photos:next(..., "cover", "fs", source, query)` 的 `source`＝`"web"` 走網路來源（Wikimedia Commons，`query` 空字串＝精選風景）、省略或 `"local"` 是本機資料夾；網路失敗主機自己退回本機（結果的 `source`、`note` 說明），結果的 `credit`（作者｜授權｜來源頁）寫進 app log、不畫在畫面上。app 用設定（`source`、`web_query`）選，預設 local。

## 0. 開工前（一般模式；vibe 模式照上面一節）

```
bin/weave doctor             # 逐項檢查環境；有 [缺] 先處理（建置產物缺的話跑 make）
```

寫 app 的 API 說明由契約產生，看這份、不要憑記憶：`build/gen/api.md`（`make gen` 產生；`bin/weave demo`、`make test` 也會產生）。
範例：`examples/comfort/`（`app.toml` 宣告需要的能力，`main.lua` 是 app）。

## 1. 設計確認（畫面長什麼樣還沒定時，先做這步）

沒有人確認過畫面長相之前**不要寫 app**。（只是改顏色、間距這種明確要求可以直接做。）

1. 對每一種要支援的螢幕，手寫一份場景 JSON（格式見 `build/gen/api.md` 的「場景」；mask 的 bits 用 `bits_hex` 或 `bits_b64`）。
2. 用板子的真規格驗證並出圖：

```
bin/weave mock waveshare-esp32-s3-epaper-1.54g scene.json -o out/design-epaper.png
bin/weave mock waveshare-esp32-c6-touch-lcd-1.83 scene.json -o out/design-c6.png
```

- 中文（或任何 ASCII 以外的字）用 `raster_text` 捷徑，不用自己算遮罩：`{"kind":"mask","raster_text":"AI 用量","px":16,"x":4,"y":4,"color":"black"}`（`px` 是字高；靠右對齊用 `"right": 右緣 x` 代替 `x`）。
- 場景不合規格會被整份拒絕，並印出**第幾個元素、違反哪一條**（例如 `元素 #1：glyph_missing`），exit code 1，不會出圖。
- 這是設計預覽：沒有經過 Hub、不是節點讀回來的，**不能當驗收證據**。
- 把兩張圖給人看，確認後才進下一步。板子 id 看 `boards/*.toml`。

## 2. 寫 app 並在模擬節點上驗證

```
bin/weave app new <name>             # 從範本在工作區產生 <name>/，並做成它自己的 git repo（工作區見 `bin/weave config`；已存在會拒絕覆蓋；--dry-run 只列出會建立的檔案）
bin/weave app test <name>            # 跑這個 app 自己 repo 裡 tests/ 的 unittest
```

寫法規則（細節在 `build/gen/api.md`）：

- 會睡覺／電子紙這類省電螢幕：內容沒變就不要 `show`（每次刷新都耗電）；每個週期仍用 `node.sleep` 的 `hint(秒)` 或 `show(scene, 秒)` 的第二個參數告訴節點「下次什麼時候再來」。
- `app.toml` 可以有 `version = "1.3"`（給人看的版號，1–24 字；工作台顯示成「v1.3・11/24 更新」，commit 訊息與 SHA 只在詳細頁）。
- app 自己的設定放 `app.toml` 的 `[settings]`（頂層可有 `interval_minutes`），main.lua 用 `weave.settings` 讀；`weave.now()` 是單調時鐘，日期時間要向提供者要。
- 要讓使用者在設定頁調的選項，用宣告式寫法（`[settings.<鍵>]`，`kind` 只有四種；畫面由系統統一畫，app 不自己做設定頁；規則的唯一定義在 `hub/settingsdecl.py`）：

  ```toml
  [settings.sort]                       # choice：2–6 個大選項選一個
  kind = "choice"
  label = "排序"                        # 設定頁上的名字（省略＝鍵名）
  options = ["到期日", "加入順序"]
  default = "到期日"
  [settings.sound]                      # toggle：開／關
  kind = "toggle"
  default = true
  [settings.every]                      # number：整數，min、max 一定要寫（設定頁用 － ＋ 調）
  kind = "number"
  min = 5
  max = 60
  step = 5
  unit = "分鐘"
  default = 30
  [settings.title]                      # text：文字（裝置沒有鍵盤，設定頁只顯示；改它用主機或手機）
  kind = "text"
  max_len = 32
  default = ""
  ```

  值照舊用 `weave.settings.<鍵>` 讀；app 跑著的時候被改了，`weave.on_settings(function(settings) … end)` 收到新的整份值（`weave.settings` 也已原地換成新的）。
  `weave deploy set <app> 鍵=值` 與裝置上的設定頁用同一份驗證（choice 要在選項裡、number 要在範圍內、text 不超過 max_len）。舊的 `key = value` 寫法完全不變，不會出現在設定頁。
  一個 app 最多宣告 8 項；設定要粗粒度，只留幾個大選項。要放在首頁的小工具另外宣告 `[widget]`，「放在首頁：不放／小格／整排」由系統在同一頁處理。
- 「一列一個項目」的畫面用 `weave.layout.bar_list`／`notice`，不要自己算座標；它會依螢幕選字級、挑顏色、列數太多時自動縮。
- 天氣預報用 `ha.entity` 的唯讀方法 `forecast`（`ha:forecast("weather.xxx", "daily")`，回 `days`：每天 `datetime`、`condition`、`temperature`、`templow`、`precipitation`，加 `now`、`utc_offset_minutes`）；
  整理成字串用 `weave.forecast`（`runtime/lua/forecast.lua`：今天是哪天、日期、星期、高低溫、雨量、狀況中文、低電量）。E1002 這類慢刷螢幕不放時鐘與現在的溫度，只放預報。
- 大螢幕（800×480 一類）的整頁版面用 `weave.layout.photo_full`／`photo_sidebar`／`card_grid`／`hero_list`／`bar_panel`／`today`（用法與限制見 `runtime/lua/layout_panels.lua` 檔頭；每個都有 `*_capacity`）。
  文字由 app 給字串、版面自己決定字高：`local render = weave.layout.renderer(weave.need("text"))`，把 `render` 放進 opts；沒有 raster.text 就退回 ASCII。
  時間由 app 給字串，版面不讀時鐘；電子紙整頁刷新要 15–20 秒，不要每分鐘更新時間，建議整點更新或只給日期。照片先用 `weave.layout.photo_area` 取得大小再向 photo.library 要。

- 不要在 `main.lua` 出現板子 id、寬高數字；尺寸、調色盤、字級都從 `.spec` 讀，排版用 `weave.layout`。
- 每個需要的能力寫進 `app.toml` 的 `[needs.<名字>]`：`kind`、`count`（`one`／`all`）、`optional`、`where`。
  選用而沒有時 `weave.need()` 回 `nil`，要判斷。
- 呼叫方法一定檢查 `res.ok`；被拒絕（場景不合規格、離線、權限不足）時 `res.error` 是原因，寫進 `weave.log`。
- 沙箱只有 `weave`、`string`、`table`、`math`、`coroutine`；沒有 io／os。`print` 等於 `weave.log`。
- 檔案太長可以拆：`require "ui.keys"` 讀 app 目錄裡的 `ui/keys.lua`（只限自己目錄裡的 `.lua`，同一個沙箱，載入一次；規則見 `build/gen/api.md`）。

一個指令跑完整驗證（示範 app comfort；要驗你的 app 就先看下面的手動流程）：

```
bin/weave demo                       # 結束碼 0；產生 out/epaper.png、out/c6.png、out/trace.jsonl
bin/weave demo --board <板子 id 或 .toml> # 多加一塊假板子，驗證 app 不改就能顯示或被明確拒絕
bin/weave demo --no-host             # 不啟動主機服務節點（沒有 raster.text），看 app 的退路
```

驗自己的 app（三個終端機，或後台執行）：

```
bin/weave app run <工作區>/<name>                 # 前景：啟動 Hub 並載入 app，Ctrl-C 結束
bin/weave sim waveshare-esp32-s3-epaper-1.54g --name epaper   # 另一個：電子紙假節點
bin/weave sim waveshare-esp32-c6-touch-lcd-1.83 --name c6     # 另一個：C6 假節點
bin/weave pool                       # 看能力池：哪些節點、哪些能力、規格
bin/weave set epaper temp 24.5       # 注入感測值（也能對觸控注入 JSON 事件）
bin/weave press c6 boot              # 模擬按下按鈕（down、up、click）
bin/weave shot c6 -o out/c6.png      # 從節點讀回畫面存成 PNG（會附身分證據）
```

app 要等它**必要**的能力都出現在能力池後才啟動（再等 0.6 秒讓同時上線的節點到齊）；
啟動時綁定就固定了，所以選用的能力（例如 raster.text）要先於 app 上線。

### 驗證時間相關的邏輯（定時輪詢、退避、強制重畫）：用虛擬時鐘，不要真的等

`weave app run` 是真實時間，只適合看「這一次」的畫面。要驗 15 分鐘輪詢、30 分鐘退避、2 小時強制重畫，用測試環境：
`AppHost(hub, 目錄, virtual_clock=True)` 啟動 `weave-rt --virtual-clock`，之後 `host.advance(秒)` 才會往前，
app 的 `weave.sleep`／`weave.every`／`weave.now` 都跟著走，途中到期的睡眠依序各在它到期的那一刻醒來。
資料來源、`node.sleep` 的計時要用同一個假時鐘（`SimNode(..., clock=)`，外掛的資料來源也一樣）。
完整範例：`tests/support_env.py`（`Env.tick(秒)`）與 `tests/test_photo_example.py`。app 的模組（`require`）也是在這個環境裡跑，
所以時間規則靠這種端到端測試驗，不靠單元測試個別函式。

### 資料來源（能力提供者）與假資料

app 不自己跑指令或連網；要新的資料就做成能力（本體的例子：`photo.library`，核心在 `sim/photos.py`，契約在 `contract/capabilities.toml`；自己的能力放外掛，見 `docs/plugins.md`）。
- 測試用 `<app>/fixtures/` 的假資料，不要在單元測試裡叫真的外部程式。
- 手動看：`bin/weave sim host-services --name host`（照片資料夾、HA、主機動作都讀主機真正的設定；外掛的能力可用 `--fixture 種類=檔案` 改成假資料）。
- 真資料可能含帳號資訊：真的輸出只放 `/var/tmp`，不要 commit；圖和 log 出現 `@` 就是漏了。
- 驗收圖：用 `weave shot` 從節點讀回畫面，存在 app 自己的 `shots/` 底下。

### 驗收要看什麼

- **看圖**：每種尺寸都不切字、不重疊、顏色在該螢幕的 palette 內（電子紙只該有白黑紅黃）。
- **看 trace**（`out/trace.jsonl`，一行一個 JSON）：`bind` 看綁到了誰、`rpc_reply` 的 `result` 看螢幕有沒有接受場景、
  `app_error`／`app_log` 看 app 自己回報的事。`grep '"app_error"' out/trace.jsonl` 應該沒有輸出。
- **證據**：`bin/weave shot <node> --json` 會回 `node_id`、`boot_id`、像素 `sha256`；
  `boot_id` 每次啟動都不同，要和 `bin/weave pool` 裡的開機編號一致，才算「這一次開機的即時結果」。
  快取的狀態、「送出成功」、「重連成功」都不算驗收。

### 你的 app 被排進螢幕排程時（`weave deploy schedule`，見 `SPEC-SCREEN-SCHEDULE.md`）

app 不用為排程改寫，但要知道這幾件事：

- **不是目前這頁時，`show` 會回 `{ ok = true, held = true }`**：平台擋下來、不送到節點，也不是錯誤。照常算你的畫面、照常記「我畫過了」；切到你這頁時平台會把你最後一張 `show` 重畫一次。所以不要用 `held` 當失敗重試，也不要因此改變「內容沒變就不重畫」的判斷。
- **換頁用的兩顆鍵由平台借走**（只有一個時段有兩頁以上時才借；預設板子宣告的 LEFT／RIGHT），你收不到它們的事件；其他鍵只有你是「目前這頁」時才送來。要用鍵的 app 靠標籤（`spec.label`）找鍵，不要寫死哪一顆。
- **`next_wake_seconds` 可能被平台縮短**（不超過下一個時段交界），所以不要拿它回頭推算「我設的間隔」。會深睡的螢幕仍然由「醒了」驅動：醒來時回 `show` 或 `hint` 都可以，目前這頁的 `hint` 在螢幕上不是你的畫面時會被平台換成你最後一張 `show`。
- **凍結時段**（`--slot 01:00-07:00=freeze`）：沒有任何 app 能 show（你的 show／hint 都回 `held`），會深睡的節點由平台直接讓它睡到時段結束；你不用處理。
- **換頁提示音**：平台在按鍵換頁時先對節點的 audio.tone 響一聲（`--page-sound on|off`），app 不用、也不要自己為換頁發聲。
- 目前只有「醒了」驅動的 app 能在會深睡的螢幕上畫；計時器驅動的 app（例如 photo-example）在睡著的螢幕上 `show` 會直接得到 `offline`，這是排程之前就有的限制。

## 3. 真機驗證（P3 才有，現在沒有）

真機韌體、真機的 `shot`、claim、Molt 更新都還不存在。**模擬的結果不得當成真機結果**；
交付時要寫明「只在模擬節點上驗證過，真機沒驗到：真的輸入、顯示效果（電子紙殘影、刷新時間）、耗電、連線」。

## 出問題時

| 現象 | 先看 |
| --- | --- |
| `app 啟動失敗`／`bind_failed` | `bin/weave pool`：需要的能力有沒有在池子裡；`app.toml` 的 `kind`／`where` 有沒有寫對 |
| 畫面沒更新 | trace 裡該螢幕的 `rpc_reply` 的 `result.error`（場景被拒絕時有第幾個元素、哪一條規則） |
| 中文標題變英文 | 池子裡沒有 `raster.text`（主機服務節點沒起來，或這台沒有 Noto Sans CJK TC：`bin/weave doctor`） |
| `weave-rt` 沒有 | `make`（或 `make build/weave-rt`） |
| 要看完整輸出 | 指令最後一行 `完整輸出：out/logs/…` |

改測試或核心程式前先讀 `AGENTS.md`；新增能力、改契約、改場景規則不屬於寫 app，不要在 app 裡繞過。
