# P1：不需要硬體的最小閉環

目標：一個指令跑起來，證明整個架構是通的——**同一份 app，同時在兩塊規格不同的假螢幕上顯示另一個節點的溫度，按假按鈕會換頁**。沒有任何真板子參與。

先讀 `DESIGN.md` 和 `AGENTS.md`。這份規格寫的是「要成立的事」，內部怎麼切由實作者決定，但下面標「固定」的不能改。

## 完成時要看到的

```
make test          # 全過
bin/weave demo     # 結束碼 0，產生：
  out/epaper.png   # 200×200，四色
  out/c6.png       # 240×284，彩色
  out/trace.jsonl  # 每一次連線、宣告、綁定、發布、RPC、驗證結果
bin/weave pool     # demo 執行中（或 --demo）印出能力池：哪個節點、哪些能力、規格
```

demo 的劇本（無畫面、決定性、幾秒內跑完）：

1. 啟動 Hub。
2. 啟動三個模擬節點：電子紙板、C6 板（都由 `boards/*.toml` 產生）、以及 host 服務節點（提供 `raster.text`）。
3. 安裝並啟動 `apps/comfort`。它需要：所有 `display.scene`、一個 `sense.temperature`、一個 `sense.humidity`（選用）、所有 `input.button`（選用）、一個 `raster.text`（選用）。
4. 電子紙節點發布溫度 23.5、濕度 61。兩塊螢幕都顯示第一頁（溫度大字＋中文標題「室內」，中文經 `raster.text` 點陣化成遮罩）。
5. 模擬按下 C6 的 BOOT。兩塊螢幕都換到第二頁（濕度）。
6. 對兩個節點呼叫 `display.scene.snapshot`，存成 PNG。

## 各部分

### 契約與產生器（`contract/`）
- `contract/gen.py` 讀 `capabilities.toml`，產生到 `build/gen/`：Python 用的定義、給 agent 讀的 `api.md`（Lua 寫法）、C 標頭（topic 與列舉，P1 只需渲染器用得到的部分）。
- 契約草稿可以修（欄位不夠、型別不對），但能力定義仍只在這一個檔案。

### 連線（`link/`，Python）
- **固定**：frame、HELLO、ACCEPT、Message profile 的指令（SUBSCRIBE／UNSUBSCRIBE／PUBLISH／DELIVER／ACK）位元組格式完全照 `deps/borrowlink/docs/PROTOCOL.md`。用文件裡的 golden vector 測；另外把 `deps/borrowlink/src/wire.c` 編成共享函式庫，用 ctypes 交叉比對 Python 與 C 的編碼結果（至少 beacon、frame、HELLO、ACCEPT）。
- Stream binding（本專案提出、之後要回寫 BorrowLink draft-3）：TCP，每個 frame 前面加 `channel(1 byte：0 Control、1 Reliable、2 Realtime)＋length(2 bytes，big-endian)`。把這段寫成 `docs/stream-binding.md`，當作給 BorrowLink 的提案稿。
- session：HELLO → ACCEPT，profile Message、RELIABLE、`KEEP_CONNECTED`；seq 不連續就 RESET。P1 只做這條路徑，其他 profile 回 `UNSUPPORTED_PROFILE`。
- P1 的安全：只聽 127.0.0.1，節點帶一個預先配好的 token（放在 HELLO 之後的第一則訊息或 stream binding 的開場，寫進文件）。BLE bonding 不在 P1。

### 聚合（`hub/`，Python）
- broker：照 Message profile 的語義（精確 source＋topic、lease、`ONLINE_ONLY`／`LATEST`／`FIFO_BOUNDED`、容量不足回 `NO_CAPACITY`、DELIVER 的來源由 Hub 填）。
- 保留 topic（`contract` 的 `[topics]`）：宣告、RPC 請求、RPC 回覆、目錄變動。RPC 由 Hub 依目標節點轉送，不靠訂閱。
- 目錄：合併各節點宣告；可用種類與規格條件查詢。節點斷線要從池子移除並發目錄變動。
- 綁定：把 app 的 `needs` 對到能力。`count = "one"` 且有多個符合時，P1 用穩定的規則選（節點 id 排序）並在 trace 記下「有多個可選」。
- 權限：四類開關存在，P1 全部「自動」，但每次 RPC 都過這個檢查點（之後才有地方接「先問我」）。
- payload 用 CBOR。自己寫一個最小子集（整數、bytes、text、array、map、bool、null、float64），用 RFC 8949 附錄 A 的範例測。

### 場景（`scene/`，C）
- 型別、`validate`、`render` 三段，純函式、無全域狀態、不配置 heap（呼叫者給緩衝區）。
- validate 檢查：邊界（線寬算進去）、顏色在 palette 內、字級存在、**字符在該字級的度量表內**、元素數與遮罩大小上限。任何一項不過，整份拒絕，回傳第幾個元素與原因。
- render 輸出每像素一個 palette 索引的 framebuffer。
- 字型：ASCII 三個字級的點陣字（用可自由使用的字型並註明授權與來源）。中文不進裝置端字型，一律走 `raster.text` 的遮罩。
- 編成 `libweave_scene.so` 給 Python（ctypes）用，P3 時同一份原始碼編進韌體。
- 測試至少包含：越界被拒、未知顏色被拒、缺字被拒（U+2013）、折線底部線寬溢出被拒、同一場景渲染兩次結果位元相同。

### App 執行器（`runtime/`，C＋Lua）
- `weave-rt`：Lua 5.4（原始碼 vendored 到 `deps/lua`，註明版本與授權）加上 `weave` 模組。P1 的 `weave-rt` 用 stdin／stdout 的行式訊息和 Hub 溝通（app 放在 Hub 上跑時的實作細節；之後換成直接講 BorrowLink 不影響 app）。
- 沙箱：不開 `io`、`os.execute`、`package.loadlib`、`debug`；只有 `weave`、`string`、`table`、`math`、`coroutine`。`require` 是沙箱自己的版本：`weave` 加上 app 目錄裡的 `.lua` 模組（點分名稱，跳出 app 目錄一律拒絕，每個 app 載入一次；見 `build/gen/api.md` 的「拆成多個檔案」）。
- **固定**的 app 寫法（之後所有 app 和 agent 文件都照這個）：

```lua
local weave = require "weave"
local screens = weave.need("screen")          -- count="all" → 陣列；count="one" → 單一物件；選用且沒有 → nil
local temp = weave.need("temp")
temp:on("value", function(v) ... end)          -- 訂閱數據點
local res = screens[1]:show(scene)             -- 呼叫方法，回傳 result 表
weave.sleep(1.0)                               -- 協程式等待，不卡住其他回呼
weave.every(60, fn)
weave.log("...")
-- 每個能力物件有 .node、.kind、.spec
```

- `weave.layout`：純 Lua 的小函式庫，至少 `big_number(spec, {title=, value=, unit=})`，依 `spec` 的寬高、palette、字級排出合法的場景（四色螢幕用 red 當強調色；彩色螢幕用 blue）。標題是遮罩時要置中。
- app 出錯（Lua 錯誤、場景被拒）要進 trace，不能讓 Hub 掛掉。

### 模擬節點（`sim/`，Python）
- 由 `boards/<id>.toml` 產生：照宣告提供能力，`display.scene` 用 `libweave_scene.so` 驗證與渲染並保存 framebuffer；`snapshot` 回傳它。
- 可由測試或 CLI 注入：按鈕事件、觸控事件、感測值。
- host 服務節點提供 `raster.text`：用 Pillow＋系統的 Noto Sans CJK TC 排版成 1 bpp 遮罩（找不到字型時能力不宣告，app 的選用需求就拿到 nil）。
- 模擬節點和真節點走同一條連線路徑（真的開 TCP 連 Hub），不抄捷徑。

### 指令（`bin/weave`）
`demo`、`pool`、`hub`（前景執行）、`sim <board>`、`app run <dir>`、`press <node> <button>`、`set <node> <cap> <value>`、`shot <node> -o x.png`。輸出用白話繁體中文；`--json` 給 agent。

## 驗收時我會做的事

- 看 `out/epaper.png`、`out/c6.png`：版面在兩種尺寸都不切字、不重疊，中文標題看得懂，電子紙只出現四色。
- 把 `apps/comfort/main.lua` 裡的板子名稱搜一遍：不該出現任何板子 id 或寬高數字。
- 新增第三塊假板子（只加一個 `boards/*.toml`，例如 128×64 單色）後重跑 demo，app 不改就要能顯示，或被 validator 明確拒絕並在 trace 說明原因。這一項請自己先做一次，把結果寫進回報。
- 拔掉 `raster.text` 節點重跑：app 要退回英文標題，不是當掉。

## 不在 P1

真板子、ESP-IDF、BLE、BorrowLink C 端的 session（P2）、瀏覽器畫面、MCP、Molt、esp32-bench 整合、app 放到裝置上跑。
