# Metalio E-Ink 4 第一波（M1 板子與底層、M0 排版試驗、BorrowLink HTTP profile）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Metalio E-Ink 4 跑 EdgeWeave 自己的節點韌體：開機、連 Hub、800×480 墨水屏以直向 480×800 顯示場景、觸控與七顆鍵進得來、電量讀得到、Molt OTA 可用；同時量出「裝置上排一頁中文」的實際成本，決定要不要用 LVGL；並在 BorrowLink 上游補上 HTTP profile 的編解碼。

**Architecture:** 照 DESIGN.md 4.6 分層。板子層 `firmware/idf/metalio/components/metalio_board` 只管硬體（驅動沿用 CloudZao MIT 程式碼、保留版權聲明）；Wi-Fi、node_core、Molt、fbstore 沿用 `firmware/idf/common` 與既有 `edgeweave_node` 元件的做法（互動型、不深睡的節點以 lcd349 為範本，電子紙刷新以 e1002 為範本）。HTTP profile 只在 `~/Projects/edgeweave-borrowlink` 改，edgeweave 不動線格式。

**Tech Stack:** ESP-IDF v5.5（與 e1002／lcd349 相同的 `bin/weave device build` 流程）、C／C++、Python 3.14 標準函式庫＋unittest、BorrowLink 純 C（無 heap）。

**Spec:** `SPEC-METALIO.md`（含 §10 builder check 決定、§11 owner 追加）；介面稿（本波只用到「狀態列、按鍵」的約定）。

## Global Constraints

- **硬體銜接要「接一次就不用再改」的穩定度**（owner 2026-11-23）：板子層以 [CZ] 原廠驅動為底**逐項照抄**——初始化序列、時序與延遲、LUT、I2C 速率、重置順序、TCA9555 初值（[DEV] 開機 log `out=0x0a73`）、電源上電順序、重試次數。任何和原廠不同的地方都寫進 `SOURCE.md`（原廠怎麼做、我們改成什麼、為什麼），沒有理由就不改。驅動要有：I2C 逾時與匯流排恢復、BUSY 等待上限（逾時記 log、不卡死）、讀不到晶片時不當機。板子層對上的介面（`metalio_logic.h`＋node_platform hook）這一波定案，之後上層怎麼改都不動它。
- 所有說明、註解、commit 訊息用繁體中文；commit 身分 `edgeweave-labs <319481507+edgeweave-labs@users.noreply.github.com>`，不加 Claude 署名，不 push，不合併進 main（主控者驗收後合併）。
- **不碰真機**：寫手不跑 `weave device flash`、`esptool`、不開序列埠。做到 `make test` 全過＋`bin/weave device build metalio --test-values` 建得起來就停，回報給主控者。
- 測試用 `/usr/bin/python3 -m unittest`，沒有 pytest；暫存放 `/var/tmp` 並自己清掉。
- 板子事實只來自 SPEC-METALIO §2 的 [CZ]（`github.com/CloudZao/Metalio-E-INK4` @ `d12f481f4a42420634bb56a928f3959a977367d4`）與 [DEV]；寫進 toml 的每條腳位附出處代號。不從第三方 fork 推論。
- 分層守衛 `tests/test_firmware_layers.py` 必須照過：板子層不准出現 `esp_ota_*`、`ota::`、`remote_log::`；板子只呼叫 `ew_compat_init()`、`ew_compat_attach(&plat)`。
- 開機一定要把 TCA9555 P0.0（USB_MUX_SEL）拉高，否則下次燒不了錄。
- 原廠流量卡、Wi-Fi 密碼、IMEI、ICCID 不進 repo、不進 log。

## Review Focus

1. **USB 路徑被切走**：任何開機路徑（含 init 失敗提早返回）都必須先把 USB_MUX_SEL 設高——測試釘住「設 USB_MUX_SEL 高」出現在板子 init 的第一個 TCA9555 寫入，且早於任何可能 `return` 的錯誤分支。（Task 2）
2. **直向／橫向座標錯位**：場景是 480×800 直向、面板是 800×480 橫向、觸控原生 480×800 直向——三者轉換要有純函式並測四個角落，否則點選偏移、畫面鏡像。（Task 2）
3. **觸控座標落在面板外（y ≥ 800）**：那是三顆面板鍵，不能當成觸控事件送出去，也不能被當成無效值丟掉。（Task 2）
4. **周邊缺席**：SD 卡沒插、4G 模組無回應、觸控 IC 讀不到時照常開機，對應能力不宣告（不當機、不重開）。（Task 2）
5. **HTTP profile 超限**：url／headers／body 超過 caller 上限時回 LIMIT_EXCEEDED，不寫越界、不截斷。（Task 4）

---

### Task 1: 板子資料、`weave device` 認得 `metalio`

**Files:**
- Create: `boards/metalio-e-ink4.toml`
- Modify: `cli/device.py`（`BOARDS` 加 `metalio`）
- Create: `.agents/skills/board-bringup/boards/metalio-e-ink4.md`
- Modify（另一個 repo，獨立 commit）：`~/Projects/esp32-bench/bench/boards_more.py` 加 `metalio-e-ink4`
- Test: `tests/test_metalio_board.py`（新）、`tests/test_device.py`（加 plan 測試）

**Interfaces:**
- Produces: board id `metalio-e-ink4`；CLI 板子名 `metalio`；toml 段 `[pins.epd] [pins.i2c] [pins.touch] [pins.sd] [pins.modem] [pins.misc] [pins.expander]`（TCA9555 腳位用 `p0_0` 這種名字）；能力 `display`（`display.scene`，`width=480 height=800`，`palette=["white","black"]`，`refresh="partial"`，`sleepy=false`）、`touch`（`input.touch` 480×800）、`home`／`prev`／`next`／`vol_up`／`vol_down`／`side`（`input.button`）、`battery`（`sense.battery`）、`fw`（`sys.firmware`）、`log`（`sys.log`）。

- [ ] **Step 1: 寫失敗的測試** `tests/test_metalio_board.py`：`SPEC_PINS` 在測試裡獨立再打一次（照 SPEC-METALIO §2）：

```python
SPEC_PINS = {
    "EPD_MOSI": 8, "EPD_SCLK": 14, "EPD_CS": 45, "EPD_DC": 13, "EPD_RST": 18, "EPD_BUSY": 9,
    "I2C_SDA": 41, "I2C_SCL": 42, "TOUCH_INT": 1, "EXP_INT": 2,
    "SD_CLK": 38, "SD_CMD": 40, "SD_D0": 39, "SD_DAT3": 46,
    "BOOT": 0, "POWER": 3, "VIBE": 44,
    "MODEM_TX": 12, "MODEM_RX": 11, "MODEM_MRDY": 21, "MODEM_SRDY": 5,
}
EXPANDER = {"USB_MUX_SEL": "p0_0", "PA_SWITCH": "p0_1", "PA": "p0_4", "SCREEN_SOCKET_PWR": "p0_5",
            "MAIN_PWR": "p0_6", "VOL_DOWN": "p0_7", "VOL_UP": "p1_0", "TOUCH_RST": "p1_1",
            "PWR_KEY_PULSE": "p1_3", "ACCEL_INT": "p1_4"}
I2C_ADDR = {"tca9555": 0x20, "cst816s": 0x15, "pcf8563": 0x51, "bq27220": 0x55, "cx25601n": 0x6B, "sc7a20h": 0x19}
```
測試：toml 每個腳位等於上表；每個 `[pins.*]` 鍵的行內註解含 `[CZ` 或 `[DEV`；能力清單與 Interfaces 一致；`display` 的 width／height 是 480／800。

- [ ] **Step 2: 跑測試確認失敗**：`/usr/bin/python3 -m unittest tests.test_metalio_board -v` → FAIL（檔案不存在）。
- [ ] **Step 3: 寫 `boards/metalio-e-ink4.toml`**（格式照 `seeed-reterminal-e1002.toml`：檔頭出處代號、實機段、已知的坑：關機插線 -71、MSC 與燒錄互斥、中鍵／右鍵順序待真機）。
- [ ] **Step 4: `cli/device.py` 加 `"metalio": {"board": "metalio-e-ink4", "project": "firmware/idf/metalio", "chip": "esp32s3", "flash_bytes": 0x1000000, "mac_prefix": "10:20:ba", "env": "edgeweave-metalio-1.env"}`**（USB 是晶片內建 USB-Serial/JTAG，和 epd154g 一樣不需要 `usb_by_id`）。在 `tests/test_device.py` 加 `test_metalio_plan`：`weave device flash metalio --plan` 的輸出含 `0x1000000` 與 `firmware/idf/metalio`。
- [ ] **Step 5: 寫 board-bringup 筆記**：上電（側邊電源鍵長按開機、關機時插線不會列舉）、原廠備份位置與還原指令、USB_MUX_SEL、虛擬鍵座標 y=900（x 80／240／400）、已知的坑。
- [ ] **Step 6: esp32-bench 加同 id 項目**（腳位同上表），在該 repo 跑它自己的測試後獨立 commit。
- [ ] **Step 7: 跑測試確認通過**：`/usr/bin/python3 -m unittest tests.test_metalio_board tests.test_device -v` → OK。
- [ ] **Step 8: Commit** `metalio：板子資料、weave device 認得 metalio`

---

### Task 2: IDF 專案 `firmware/idf/metalio`：開機、顯示、觸控、按鍵、電量、OTA

**Files:**
- Create: `firmware/idf/metalio/{CMakeLists.txt,partitions.csv,sdkconfig.defaults,node_limits.h,.gitignore}`、`main/{CMakeLists.txt,app_main.cpp,Kconfig.projbuild}`
- Create: `firmware/idf/metalio/components/metalio_board/`：`metalio_logic.{c,h}`（純函式）、`tca9555.cpp`、`ssd1677.{c,h}`（自 [CZ] `esp_lcd_panel_ssd1677.c`＋LUT）、`board_display.cpp`、`board_touch.cpp`、`board_keys.cpp`、`board_power.cpp`、`include/metalio_pins.h`、`SOURCE.md`
- Create: `firmware/idf/metalio/components/edgeweave_node`（照 lcd349 的同名元件；共用部分已在 `firmware/idf/common`，不要複製 Molt 或 ew_compat 的邏輯）
- Modify: `Makefile`（`build/libmetalio_logic.so`）
- Test: `tests/test_metalio_board.py`（加守衛）、`tests/test_firmware_layers.py`（把 metalio 加進掃描清單）

**Interfaces:**
- Consumes: Task 1 的 `boards/metalio-e-ink4.toml`；`ew_compat_init()`、`ew_compat_attach(node_platform*)`；`node_platform` 的 `display_present_ex`、`poll_touch`、`poll_key`、`read_sensor`、`store_get/put`、`boot_info`、`log`。
- Produces（純函式，`metalio_logic.h`，給 M2 之後沿用）：
  - `void ml_rot_portrait_to_panel(const uint8_t *src_480x800_1bpp, uint8_t *dst_800x480_1bpp);`
  - `int ml_touch_classify(int x, int y, int *out_x, int *out_y);` 回傳 `ML_TOUCH_SCREEN`（座標原樣、0≤y<800）、`ML_KEY_HOME`、`ML_KEY_PREV`、`ML_KEY_NEXT`（y≥800，依 x 最近的虛擬鍵：80／240／400）、`ML_TOUCH_NONE`（座標越界 x<0、x≥480）
  - `int ml_bq27220_soc(uint16_t mv);`（電壓線性估算，與原廠 `docs/battery-soc-and-charge.md` 同表）
  - 鍵 id：`home`、`prev`、`next`、`vol_up`、`vol_down`、`side`（BOOT GPIO0）；POWER 不送給 node_core（系統保留）。

- [ ] **Step 1: 寫失敗的測試**（`tests/test_metalio_board.py` 加，純函式走 ctypes 載 `build/libmetalio_logic.so`）：
  - `test_rotation_corners`：直向 (0,0)、(479,0)、(0,799)、(479,799) 四個像素分別落在面板上的哪個像素——方向以 [CZ] `DISPLAY_MIRROR_X/Y=false`、觸控原生直向為準，實作者先讀 [CZ] `lv_adapter` 的旋轉設定，把結論寫進 SOURCE.md，測試照那個結論釘四角。
  - `test_touch_classify`：`(80,900)→HOME`、`(240,900)→NEXT`、`(400,900)→PREV`（[CZ] config.h 的對應；註解寫明「原廠說明圖相反，待真機」）、`(100,100)→SCREEN` 且座標不變、`(500,100)→NONE`。
  - `test_soc_table`：4362 mV（[DEV] 實測、原廠顯示 99%）→ ≥ 95；3300 mV → 0。
  - 原始碼守衛：`board_power.cpp` 的 init 函式中，第一個 TCA9555 寫入就把 P0.0 設高（且 MAIN_PWR、SCREEN_SOCKET_PWR 同時設高、PA 關），在任何 `return` 之前；`partitions.csv` 內容等於下面那份；SPI 腳位、SPI3、10 MHz 等於 Task 1 的表；`SOURCE.md` 列出每個沿用自 [CZ] 的檔案與 commit。
  - 周邊缺席守衛：`board_touch.cpp` 的 CST816S 讀不到 ID 時不登記 `poll_touch`（`plat.poll_touch = NULL`）、不 `abort`／`esp_restart`。
- [ ] **Step 2: 跑測試確認失敗**：`make build/libmetalio_logic.so && /usr/bin/python3 -m unittest tests.test_metalio_board -v` → FAIL。
- [ ] **Step 3: 分區表**（16MB；寫進 `partitions.csv`，檔頭註解照 e1002 寫法說明每一列）：

```
nvs,       data, nvs,      0x9000,   0x6000,
phy_init,  data, phy,      0xf000,   0x1000,
otadata,   data, ota,      0x10000,  0x2000,
factory,   app,  factory,  0x20000,  0x300000,
ota_0,     app,  ota_0,    0x320000, 0x380000,
ota_1,     app,  ota_1,    0x6A0000, 0x380000,
fbstore,   data, 0x40,     0xA20000, 0x78000,
sys,       data, fat,      0xA98000, 0x548000,
coredump,  data, coredump, 0xFF0000, 0x10000,
```
（fbstore：480×800×1bpp＝48,000 bytes，5 槽各 0x18000；之後改 2bpp 灰階＝96,000 仍放得下。`sys` 給 M2 的內建 app 與備用字型，這一波只建分區不掛載。）
- [ ] **Step 4: 實作純函式** `metalio_logic.c`，跑 Step 1 的純函式測試 → PASS。
- [ ] **Step 5: 實作板子層**：TCA9555（開機序列＝SPEC §2「開機必做」）、SSD1677（沿用 [CZ] 初始化與全刷／局部刷 LUT，局部刷新接現有 node_refresh 決策，`partial_max` 初值 4、`partial_clean` 開）、CST816S（中斷 GPIO1、RST 走 TCA9555 P1.1）、音量鍵（TCA9555 P0.7／P1.0，低有效）與 BOOT 鍵、BQ27220 讀電壓→`ml_bq27220_soc`、震動馬達 GPIO44 先只做開機短震一次（證明有接上）。每次刷新印 `epd refresh mode=full|partial rect=… n=… busy_ms=…`。
- [ ] **Step 6: `app_main.cpp`**：照 lcd349 的互動型節點（不深睡、Wi-Fi 常連），最前面 `ew_compat_init()`，接上 node_platform 後 `ew_compat_attach(&plat)`；開機先畫一張測試圖（四角各一個 L 形標記＋中間大字「EdgeWeave」，用場景渲染器畫，可用 Kconfig 關掉），用來在真機上確認方向。
- [ ] **Step 7: 分層守衛**：`tests/test_firmware_layers.py` 的板子清單加 `metalio`；跑 → PASS。
- [ ] **Step 8: 建置**：`bin/weave device build metalio --test-values` → 成功，回報映像大小（要 < 0x380000）。
- [ ] **Step 9: 全套**：`make test` → OK。
- [ ] **Step 10: Commit** `metalio：IDF 專案、板子層（SSD1677、CST816S、TCA9555、BQ27220）、分區表`
- [ ] **Step 11: 停下來回報主控者**：建置產物路徑、預計燒錄指令（`bin/weave device flash metalio --plan` 的輸出）、哪些事實還沒在真機驗過（方向、中右鍵順序、局部刷新殘影、電量表）。

**主控者真機驗收（不是寫手做）**：先用原廠開機 log（`~/Projects/maintainer/out/metalio-e-ink4/factory-boot.log`）逐項比對我們的開機 log（TCA9555 初值、各晶片 ID、電壓）；再做：燒到 factory；看測試圖四角方向；`weave shot` 讀回 framebuffer；點四角與三顆面板鍵、按音量鍵與側上鍵，看 `input.*` 事件；讀 battery；推一次 OTA v0.1.0→v0.1.1 並確認 mark_valid；最後**連續跑 24 小時**（每 5 分鐘換一次畫面、局部與全刷交替），期間不得重開機、不得卡住，log 裡沒有 I2C／BUSY 逾時。

---

### Task 3: M0 排版試驗（裝置上排一頁中文的成本）

**目的**：給 SPEC §11-2「要不要用 LVGL」一個數字。這是試驗：程式碼放 `firmware/idf/metalio/main/m0_bench.c`，Kconfig `EW_M0_BENCH` 預設關，不進正式功能。

**Files:**
- Create: `firmware/idf/metalio/main/m0_bench.c`、`docs/metalio-m0-bench.md`（結果）
- Create: `tools/m0_font_subset.py`（主機端：從可再散布的 CJK 字型產生測試用點陣字型子集，例如 Noto Sans CJK TC 的常用 3,000 字、20px、1bpp，輸出 C 陣列）

**Interfaces:**
- Consumes: Task 2 的 `ml_rot_portrait_to_panel` 與 SSD1677 驅動、場景渲染器 `scene/weave_scene.h` 的 mask 元素。

- [ ] **Step 1: 產生字型子集**：`/usr/bin/python3 tools/m0_font_subset.py --px 20 --out /var/tmp/m0_font.c`，字型與授權寫在 `docs/metalio-m0-bench.md`。
- [ ] **Step 2: 試驗程式**：在裝置上把一段固定的 600 字中文（`docs/metalio-m0-bench.md` 附原文）做斷行、排成 480×800 一頁、每字轉成 mask 元素交給場景渲染器畫進 framebuffer。分別計時：斷行排版、渲染、旋轉、局部刷新送出、BUSY 等待；並記錄執行前後的 internal RAM 與 PSRAM 剩餘量。結果用 `ESP_LOGI("m0", …)` 一行一項印出。
- [ ] **Step 3: 建置**：`bin/weave device build metalio --test-values` 加 `EW_M0_BENCH=y` 建得起來 → 停，回報主控者。
- [ ] **Step 4（主控者）**：燒錄、讀 log，把數字填進 `docs/metalio-m0-bench.md`，並寫結論：排版＋渲染 < 300 ms 且 internal RAM 剩餘 > 60 KB → 不用 LVGL，M2 照現有渲染器補「點選判定、局部刷新區域、長文排版」；否則另開一輪評估 LVGL。結論寫回 SPEC-METALIO §11-2。
- [ ] **Step 5: Commit** `metalio：M0 排版試驗程式與結果`

---

### Task 4: BorrowLink HTTP profile 編解碼（上游 repo，和 Task 1–3 平行）

**Repo:** `~/Projects/edgeweave-borrowlink`（**不是** edgeweave）。照 `docs/PROTOCOL.md` §9 與 §16 第 5 步；線格式以 §9 為準，不改。

**Files:**
- Create: `profiles/http.c`、`include/borrowlink/http.h`
- Create: `tests/host/test_http.c`（接進現有 host 測試的建置）
- Modify: `docs/PROTOCOL.md` 只補 §9 的 golden vector 段落（新增，不改既有定義）；`README.md` 的實作進度

**Interfaces:**
- Produces（無 heap、caller 提供緩衝，風格照 `profiles/message.c`）：
  - `int bl_http_encode_request(uint8_t *out, size_t cap, size_t *len, uint8_t method, const char *url, size_t url_len, const char *headers, size_t headers_len, const bl_http_limits *lim);`（只編第一個邏輯訊息的頭與 url、headers；body 由 caller 用既有 stream 送）
  - `int bl_http_decode_request(const uint8_t *in, size_t n, bl_http_request_view *out, const bl_http_limits *lim);`
  - `int bl_http_encode_response(uint8_t *out, size_t cap, size_t *len, uint16_t status, const char *headers, size_t headers_len);`
  - `int bl_http_decode_response(const uint8_t *in, size_t n, bl_http_response_view *out, const bl_http_limits *lim);`
  - `typedef struct { size_t max_url, max_headers, max_body; } bl_http_limits;`；method 常數 `BL_HTTP_GET=0x01 … BL_HTTP_OPTIONS=0x07`；錯誤碼沿用既有的 `BL_E_*`，超限＝對應 RESET reason `LIMIT_EXCEEDED`。

- [ ] **Step 1: 寫失敗的測試** `tests/host/test_http.c`：
  - golden：`GET`、url `"http://example.com/a"`、headers `"Accept: */*"` → 位元組 `01 00 14 00 0B` ＋ url ＋ headers（大端序，以 §7 的整數位元組序為準；實作者先讀 §7 確認，再把確定的 hex 寫成測試常數並抄進 PROTOCOL.md 的 golden 段落）。
  - response golden：status 200、headers `"Content-Type: text/plain"`。
  - 拒絕：method 0x00 與 0x08；header 含 CR、LF、NUL；url_len 超過 `max_url` → LIMIT_EXCEEDED 且輸出緩衝在 `len` 之外不被寫入（測試在緩衝尾端放哨兵位元組）。
  - 4xx／5xx response 正常解碼（不是錯誤）。
- [ ] **Step 2: 跑確認失敗**：`tests/host/run.sh` → FAIL。
- [ ] **Step 3: 實作** `profiles/http.c`。
- [ ] **Step 4: 跑確認通過**：`tests/host/run.sh` → 全過（含既有測試與 sanitizer 組態）。
- [ ] **Step 5: Commit**（在 borrowlink repo）`feat: HTTP profile 編解碼與 golden vectors（PROTOCOL §9、§16 第 5 步）`。edgeweave 這一波**不**更新子模組指標（Hub 端 `link/` 與 `net.http` 提供者是下一波 M6）。

---

## 不在這一波（下一份計畫）

M2 裝置端 runtime（等 M0 結論）、M3 app 安裝與 `weave.store`／`weave.settings`、App 設定宣告與首頁小工具（§11-9、10）、M4 中文離線、M5 4G、M6 借網路的 Hub 端與 GATT 元件通用化（現在的 BLE GATT 在 `firmware/idf/lcd349/components/lcd_ble`，要先抽成 `firmware/idf/common` 的元件）、M7 Molt 救援演練、電源三段與功耗自動優化（SPEC §11-11）、關機畫面。
