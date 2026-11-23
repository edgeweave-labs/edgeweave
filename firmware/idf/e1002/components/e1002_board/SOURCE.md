# 來源（reTerminal E1002 板子層）

這個元件是 EdgeWeave 自己寫的（不是從哪個 repo 複製來的）：版次、腳位、面板序列都是 2026-11-23 逐項打開下面這些來源核對過的。
版次：**Seeed reTerminal E1002 V1.2**（原理圖 2025-11-20）。依 `board-bringup` 的順序取資料，不混用版次、不從第三方 fork 推論。

| 代號 | 來源 | 用在哪 |
| --- | --- | --- |
| [SCH] | 官方原理圖 `202004321_reTerminal_E1002_V1_2_SCH_251120.pdf`（https://files.seeedstudio.com/wiki/reterminal_e10xx/res/…）第 4–8 頁 | 腳位、I2C 分配、USB 走向、按鍵與 LED 極性、電池量測電路 |
| [GFX] | Seeed 官方函式庫 `Seeed-Studio/Seeed_GFX@592af1f`：`User_Setups/Setup521_Seeed_reTerminal_E1002.h`、`TFT_Drivers/ED2208_Init.h`、`ED2208_Defines.h`、`Extensions/EPaper.cpp` | **面板初始化序列、BUSY 極性、送畫面與關機的順序**（以它為準） |
| [ZEP] | Zephyr main：`boards/seeed/reterminal_e1002/reterminal_e1002_procpu.dts`、`-pinctrl.dtsi`、`drivers/display/display_ed2208_gca.c`、`drivers/display/color_dither.c` | 腳位交叉核對、面板色索引、SPI 頻率、逾時、DSLP |
| [ESPH] | ESPHome dev `epaper_spi/models/spectra_e6.py` | 只做對照：序列和 [GFX] 不同，不採用 |

## 面板（ED2208-GCA）：查證的結果

**初始化序列**（`ed2208.c` 的 `ED2208_INIT_SEQ`）：[GFX] `ED2208_Init.h` 與 [ZEP] `ed2208_gca_hw_init` 逐位元組相同。照抄，不「改良」：
重置（RST 低 20 ms → 高 10 ms）→ `AA 49 55 20 08 09 18` → `01 3F 00 32 2A 0E 2A` → `00 5F 69` → `03 00 54 00 44` → `05 40 1F 1F 2C` → `06 6F 1F 16 25` →
`08 6F 1F 1F 22` → `13 00 04` → `30 02` → `41 00` → `50 3F` → `60 02 00` → `61 03 20 01 E0`（800×480）→ `82 1E` → `84 01` → `86 00` → `E3 2F` → `E0 00` → `E6 00` → `04`（PON，等 BUSY）。
[GFX] 的 `ED2208_Defines.h` 裡另有一個 `EPD_INIT()` 巨集，序列比較短（`06 6F 1F 17 49`、`30 08`、沒有 `13`／`41`／`82`…），和 [ESPH] 同一類；
[GFX] 的 `EPaper::begin` 實際走的是 `ED2208_Init.h`（`TFT_eSPI::init` 在 `ED2208_DRIVER` 時 include 它），所以以它為準。

**送畫面的位元組順序**（`e1002_logic.c` 的 `e1002_pack_pixels`）：
- 命令 `10`（DTM）之後，一個 byte 兩個像素、每像素 4 bit，**高 nibble 是左邊的像素**。
  [GFX] `EPD_PUSH_NEW_COLORS`：`temp1 = b >> 4`（左）、`temp2 = b & 0x0F`（右），輸出 `(COLOR_GET(temp1) << 4) | COLOR_GET(temp2)`；
  [ZEP] `color_dither.c` 的 `pack_i4_nibble`：x 為偶數（左）`<< 4`、奇數（右）放低 nibble。兩邊一致。
- 一列 `800/2 = 400` bytes、沒有補位，列由上往下，共 192,000 bytes。[GFX] 的 `EPD_HORIZONTAL_MIRROR` 在這塊板子的 Setup521 是註解掉的（不翻轉）。
- **還沒在真機驗過**：畫面的上下左右是否和人看到的一致（面板原點在哪個角）。測試圖是「六條直條由左到右」，看不出上下顛倒；真機上要用有文字的畫面確認。

**面板色索引**（[ZEP] dts 的 color-palette；[GFX] 的 `COLOR_GET` 把函式庫自己的色碼換成同一組）：0 黑、1 白、2 黃、3 紅、**4 保留不能用**、5 藍、6 綠。EdgeWeave 的色名 → 索引在 `e1002_logic.c`，不認得的色名一律拒絕，不默默變白。

**刷新流程**（`ed2208_refresh`）：重置 → 初始化序列 → `04`（PON）等 BUSY → `10` + 資料 → `12 00`（DRF）等 BUSY → `02 00`（POF）等 BUSY → `07 A5`（DSLP）。
[GFX] 沒有送 DSLP、而且初始化只做一次（之後用 `04` 喚醒）；[ZEP] 和我們一樣每次從重置開始、結尾送 `07 A5`。SPEC-E1002 A5 要求「畫完 POF＋DSLP」，所以照 [ZEP] 的順序；DSLP 之後一定要重置才叫得醒，每次刷新都從重置開始所以沒問題。

**BUSY 極性**：腳 13，網路名 `SCREEN_BUSY#`，低＝忙、高＝閒，上拉。[GFX] `CHECK_BUSY`：`delay(10)` 之後 `digitalRead(TFT_BUSY)` 為高就離開，所以等「變高」。
[ZEP] 的 dts 把它標成 `GPIO_ACTIVE_LOW`，而驅動把邏輯為真當成閒，換算下來是「物理低＝閒」，和網路名與 [GFX] 對不起來；我們以 [GFX]（Seeed 自己的函式庫、這塊板子的官方範例）為準。
**這是真機上最該先驗的一條**：每次刷新印一行 `epd refresh mode=… rect=… n=… busy_ms=… drf_ms=…`，`drf_ms` 要約 15000–20000；幾十毫秒就返回（韌體會再印一行警告）代表極性不對或面板沒在動，不要往上疊東西。

**局部刷新**（2026-11-23，`ed2208_refresh_window`）：只驅動畫面裡改變的那一塊，其他地方不動。**這一節整個沒在真機驗過**（只驗了指令位元組與流程順序，見 `tests/test_e1002_board.py` 的 `PartialWindow`、`PartialDriver`）。
- **出處的結論**（2026-11-23 逐個打開原始碼）：
  | 來源 | 有沒有局部視窗指令 | 內容 |
  | --- | --- | --- |
  | Seeed_GFX@592af1f（官方，這塊板子的函式庫） | **沒有** | `ED2208_Defines.h` 的 `EPD_SET_WINDOW(x1, y1, x2, y2)` 是空巨集；`Extensions/EPaper.cpp` 的 `EPaper::update(x, y, w, h, data)` 只把 x、y 往下取 8 的倍數（註解 `only support x, y multiple of 8 (floor)`）、推一塊較小的資料就 `EPD_UPDATE()`，沒有送任何視窗（推論，沒實驗過：控制器會把那一小塊資料當整頁資料），不能當局部刷新的做法 |
  | Zephyr `display_ed2208_gca.c` | 明寫不支援 | `LOG_ERR("Partial updates not supported")` |
  | ESPHome `spectra_e6.py` | 沒有 | 整頁 |
  | **GxEPD2**（ZinggJM/GxEPD2 master，`src/epd7c/GxEPD2_730c_GDEP073E01.cpp`，同樣 7.3 吋 800×480 Spectra 6） | **有** | `_setPartialRamArea(x, y, w, h)` 與 `refresh(x, y, w, h)` |
  官方（Seeed）沒有可用的做法，所以照 GxEPD2。**兩邊不一致的地方**：GxEPD2 對這顆面板標「Controller: unknown」，初始化序列是 Seeed_GFX `EPD_INIT` 巨集那一版（`BTST2 6F 1F 17 49`、`PLL 08`），和我們用的 `ED2208_Init.h` 那一版（真機驗過的整頁序列）不同；
  我們整頁一個 byte 都沒動，局部只在 PON 之後多送視窗與 CDI，沒有採用 GxEPD2 的初始化。**GxEPD2 的局部指令用在 ED2208-GCA 上，是假設兩者同一顆晶片族——要真機驗。**
- **位元組**（`e1002_logic.c` 的 `e1002_window_params`，對照 GxEPD2 `_setPartialRamArea`）：命令 `0x83`，後面 9 個 byte：`xs_hi xs_lo xe_hi xe_lo ys_hi ys_lo ye_hi ye_lo 0x01`，其中 `xe = x + w - 1`、`ye = y + h`（GxEPD2 註解 `controller issue (one more)`：y 的終點多 1，x 沒有）。
  例：整頁 `00 00 03 1F 00 00 01 E0 01`；視窗 (8,20,32,40) 是 `00 08 00 27 00 14 00 3C 01`。
- **流程**（GxEPD2 `writeNative`／`refresh(x,y,w,h)`）：重置 → 初始化序列 → `04`（PON，等 BUSY）→ `83` 視窗 → `10` ＋視窗內的 4 bit 資料（每列 w/2 byte、共 h 列）→ `83` 視窗（再送一次）→ `50 FF`（CDI＝border floating；初始化序列裡是 `50 3F`，整頁刷新不改）→ `12 00`（DRF，等 BUSY）→ `02 00`（POF）→ `07 A5`（DSLP）。
  GxEPD2 的 `refresh(partial)` 整頁版送的是 `50 3F`，局部版才送 `50 FF`，所以 CDI 只在局部路徑改。每次刷新都從重置開始（我們的整頁就是這樣），所以局部之後下一次整頁的 CDI 一定回到 `3F`，不需要另外還原。
- **x 對齊**：GxEPD2 的 4 bit 路徑（`writeNative`）要求 x 與寬度是 2 的倍數（一個 byte 兩像素）；Seeed_GFX 的 `update` 說 x、y 取 8 的倍數；1 bpp 位圖路徑取 8。我們取較嚴的 **x 起點往左對齊到 8、右緣往右對齊到 8**（面板寬 800 是 8 的倍數，不會超出），y 不對齊（GxEPD2 的 y 沒有限制）。
  放大出來的區域用新畫面的內容（和舊畫面相同的像素），畫面上看不出差別；`e1002_align_window` 有測試。
- **刷新時間不會縮短**：Spectra 6 沒有快速波形，局部刷新一樣約 15–20 秒（GxEPD2 的 `partial_refresh_time` 也是 15000 ms、`hasFastPartialUpdate = false`）。好處是只動那一塊（不閃整頁、也不會洗掉別處），代價是**連續局部刷新會讓白色逐次偏藍**，所以核心限制連續次數（原本 `partial_max = 4`）並由 Hub 每天夜間整頁洗白一次。**2026-11-23 owner 真機目視確認局部刷新造成漸層偏藍，板子 toml 先把 `partial_max` 改成 0（關閉），之後 owner 決定局部和整頁交替：`partial_max＝1`、`partial_clean＝true`（局部之後下一次醒來沒變也整頁洗一次，見 `docs/sleep-cycle.md` 第 8 點；測試用 `--partial-max`／`--partial-clean`／改過的副本換設定）。**
- **決策不在這一層**：什麼時候整頁、什麼時候局部、沒變就跳過，全在節點核心（`firmware/node_core/node_refresh.c`）；板子層只照 `node_present` 做（`app_main.cpp` 的 `p_present_ex`）。
- **刷新期間的按鍵**：一次刷新約 20 秒，核心被阻塞在 `display_present_ex` 裡不輪詢按鍵。`ed2208.c` 的 `wait_idle` 每個 BUSY 輪詢週期呼叫一次 idle hook（`ed2208_set_idle_hook`），`board_display.cpp` 在每次刷新前後把 `board::keys_sample` 掛上去／拿下來：等面板時繼續去彈跳取樣、事件進 48 格佇列，刷完核心用 `keys_poll` 照順序取（**沒在真機驗**：刷新期間按鍵，刷完之後 Hub 要收到）。
- **真機要看的**：log 每次刷新印 `epd refresh mode=full|partial rect=x,y,w,h n=<連續局部次數> busy_ms=… drf_ms=…`。先確認局部時 `drf_ms` 也約 15000、視窗外的畫面沒有被改、視窗邊緣沒有殘影或錯位（y 的終點 `+1` 是不是對；x 的對齊夠不夠）；連續做 4 次之後看白色有沒有偏藍、第 5 次整頁會不會洗回來。

**逾時**：PON／POF 5 秒、DRF 40 秒（[ZEP] 的 `BUSY_TIMEOUT_MS`／`REFRESH_TIMEOUTMS`）；逾時不中止流程，記在統計裡並印 ERROR。
**SPI**：SPI2、mode 0、4 MHz（[ZEP] `mipi-max-frequency`；[GFX] 用 10 MHz）、CS 自己控制：命令與參數每個 byte 各一次 CS（[GFX] `writecommand`／`writedata`），畫面資料整串拉著 CS（[ZEP] `frame_incomplete`），分 4000 bytes 的內部 DMA 緩衝送（不從 PSRAM 直接 DMA）。

## 其他周邊

- **按鍵** KEY0／KEY1／KEY2＝GPIO 3／4／5，10K 上拉、按下為低（[SCH] 第 5 頁）。左右語意兩個來源相反（[ZEP] 3＝Refresh、4＝Left、5＝Right；[WIKI] 註解寫 4＝右、5＝左），原理圖只有 KEY0..2，所以事件只帶 0／1／2 的中性編號，待實機確認。
- **LED** GPIO6：SYS_3V3 → 10K → LED → GPIO6，低電位才亮（[SCH] D7、[ZEP] `GPIO_ACTIVE_LOW`）。
- **蜂鳴器** GPIO45：GPIO → 1K → NPN → 被動蜂鳴器，高電位＝響；用 LEDC（[ZEP] ledc0 channel 0）。GPIO45 是 strapping 腳（平常低）。
- **電池** `VBAT_EN`（GPIO21）拉高 → 等 10 ms（[ZEP] `power-on-sample-delay-us = 10000`）→ 讀 ADC1 通道 0（GPIO1）→ ×2（10K／10K 分壓）→ 拉低。百分比用 3300–4200 mV 的直線，**沒有拿真電池校準過**（epd154g 那塊量過滿電只到 4.08 V，這塊還沒量）。
- **SHT40** I2C0（GPIO19／20）0x44，命令 `FD`（高精度），等 ≥ 10 ms，讀 6 bytes（T、CRC、RH、CRC；CRC-8 多項式 0x31、初值 0xFF；T ＝ −45 ＋ 175·S/65535、RH ＝ −6 ＋ 125·S/65535，夾在 0–100）。
- **I2C1**（GPIO39／40）是 SY6974B 充電晶片 0x6B（[SCH] 第 4 頁、[ZEP] i2c1）。SPEC-E1002 的表原本把它寫在 I2C0，原理圖與 Zephyr 都不是，已改正；這次韌體不讀它。

## 這塊板子和 epd154g 不一樣的地方（所以不是照抄）

- USB 是 **CH340** 轉 UART0（GPIO43／44）；晶片原生 USB 的腳（GPIO19／20）被當 I2C0。console 走 UART0。DTR／RTS 經 BC817 接 EN 與 GPIO0，esptool 任何時候（含深睡中）都能自動進下載模式。
- 晶片看不出 USB 主機有沒有接上（沒有 VBUS 偵測腳，充電晶片的狀態要讀 I2C1），所以**沒有「有線待命」**：沒有 `wired_present`／`wired_wait`，一律走深睡循環。要在接著 USB 時看 log，用 `weave device log <節點> --wait 秒`（經 Hub，節點一醒來就 hold）。
- 面板沒有電源開關腳：深睡時靠 DSLP（`07 A5`）省電，RST 要鎖在高電位（`board_power.cpp`）。
- framebuffer 800×480、每像素 1 byte ＝ 384,000 bytes，放 PSRAM；睡前存檔是 4 bit 打包的 192,000 bytes，存在 `fbstore` 分區（`firmware/idf/common/ew_fbstore`）。
- 麥克風（U17）在原理圖上被打叉＝未焊；觸控網路名（TOUCH_INT／TOUCH_RES）E1002 沒有觸控。兩者都不用。

## 節點核心的容量（`firmware/idf/e1002/node_limits.h`）

800×480 的整張圖一則 `show` 約 192 KB、`snapshot` 回讀 384,000 bytes，核心的預設（接收緩衝 16 KB、framebuffer 131,072、64 個元素）不夠。
容量是編譯時的值，由板子自己的標頭用 `-include` 覆寫（`NODE_RPC_MAX` 256 KiB、`NODE_FB_MAX` 384,000、`NODE_MAX_ELEMENTS` 128、`NODE_POOL_BYTES` 8192）；
Linux 版（Makefile）與 ESP-IDF 專案帶同一個檔案，其他板子沒有覆寫、行為不變。`node` 結構（內含 256 KiB 接收緩衝）與 framebuffer 都由 `app_main` 放在 PSRAM。
