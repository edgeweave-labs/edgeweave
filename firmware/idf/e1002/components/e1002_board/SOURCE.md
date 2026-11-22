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
**這是真機上最該先驗的一條**：每次刷新印一行 `epd refresh n=… busy_ms=… drf_ms=…`，`drf_ms` 要約 15000–20000；幾十毫秒就返回（韌體會再印一行警告）代表極性不對或面板沒在動，不要往上疊東西。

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
