# 來源

這個目錄的驅動是全新手寫（不是從別的 repo 複製的），腳位與行為的依據：

- 腳位表：https://github.com/aiken/esp32-s3-touch-lcd-3.49 `Examples/ESP-IDF/10_LVGL_V9_Test/main/user_config.h`
  （V2／PCB Rev2.0：QSPI CS=9、PCLK=10、D0-D3=11-14；RST 用 GPIO21 手動脈衝；TE 不用；
  觸控 I2C SDA=17、SCL=18、位址 0x3B，不接中斷腳；背光腳：該檔寫 GPIO42，已被原理圖更正為 GPIO8，見最後一節「2026-11-19 背光」）。
- 面板與觸控驅動：Component Manager 的 `espressif/esp_lcd_axs15231b`（QSPI＋I2C 觸控同一個包，
  用法見它的 readme：`AXS15231B_PANEL_IO_QSPI_CONFIG`、`esp_lcd_touch_new_i2c_axs15231b`）。
- 背光：原本寫「不驅動」（kids-calendar 的 `lcd_bl_pwm_bsp` 沒呼叫、用錯腳位 GPIO42 螢幕黑屏）；這個說法已作廢，現在驅動 GPIO8，見最後一節「2026-11-19 背光」。
- TCA9554 一律不碰：Techpad 的 bring-up 紀錄（http://www.techpad.in/2026/08/building-a-unified-firmware-for-the-waveshare-esp32-s3-touch-lcd-3.49/）
  動到 EXIO1 背光會死；Waveshare 自己的 ADC 範例和背光範例在這支腳上互相矛盾。
- 面板原生 172×640、RGB565：aiken 的 AGENTS.md（SPI3_HOST 40MHz、300ms 前置延遲＋GPIO21 reset 脈衝）。
- 電池 ADC1_CH3（GPIO4）、3:1 分壓：同一個 AGENTS.md 的技術棧表格。
- BOOT＝GPIO0：ESP32-S3 的標準 strapping／下載鍵，B 段要在真機確認（安全模式＋深睡喚醒都靠它）。

沒有拿：LVGL（EdgeWeave 的場景是自己的宣告式格式，走 `scene/` 渲染器，不經 LVGL）、
語音／IMU／RTC／SD（Touch Bar 用不到）、OTA 以外的產品功能。

## 2026-11-19 補充：腳位以 Waveshare 原理圖為準（觸控第三輪）

- 上面引用的 aiken `10_LVGL_V9_Test/user_config.h` 的「V2 pinout」註解（LCD_RST＝EXIO5、背光 GPIO42）和 Waveshare 官方原理圖不符：
  原理圖（https://files.waveshare.com/wiki/ESP32-S3-Touch-LCD-3.49/ESP32-S3-Touch-LCD-3.49-Schematic.pdf）是
  LCD_RST＝IO21（R27 0R）、LCD_BL＝IO8、TP_SDA/TP_SCL＝IO17/IO18、TP_INT＝TCA9554 的 EXIO0、LCD_TE＝EXIO5、BL_EN＝EXIO1。
  aiken 自己的 AGENTS.md 與 kids-calendar 也已改回 RST＝21、BK＝8。
- 完整腳位表與出處行號在 `boards/waveshare-esp32-s3-touch-lcd-3.49.toml`（`[pins.*]`、`[[i2c_scan]]`）；韌體的開機 I2C 掃描清單由它產生。
- AXS15231B 資料手冊 V0.5（https://files.waveshare.com/wiki/common/AXS15231B_Datasheet_V0.5.pdf）：§1.5.1 觸控與顯示共用同一條 RSTN；
  §4.1.2 重置後至少 200 ms 才開始回報（重置寬度至少 5 ms）；§3.2.2.30 SWRESET(0x01) 在預設下可能連觸控一起重置；
  §1.5.1 外部 flash 存觸控韌體與 LCD 初始化碼，主機只需送 Sleep out 與 Display on。

## 2026-11-19 背光：IO8、低電位有效（取代上面「背光不驅動」）

起因：真機序列埠 log 出現 `display off 18877499 ms at that time`（韌體約 5 小時前就因閒置呼叫了 display_off），
但面板一直是亮的。原因：display_off 只送 DISPOFF（`esp_lcd_panel_disp_on_off false`），背光是獨立的 LED 升壓，DISPOFF 管不到；
而 backlight_* 原本全是 no-op。

- 腳位：Waveshare 原理圖 https://files.waveshare.com/wiki/ESP32-S3-Touch-LCD-3.49/ESP32-S3-Touch-LCD-3.49-Schematic.pdf
  LCD_BL＝IO8；BL_EN＝TCA9554 的 EXIO1（照舊不碰，只用 GPIO8）。
- 參數：aiken/esp32-s3-touch-lcd-3.49 的 `Examples/Arduino/10_LVGL_V9_Test`：`user_config.h` 的 `EXAMPLE_PIN_NUM_BK_LIGHT GPIO_NUM_8`；
  `src/lcd_bl_bsp/lcd_bl_pwm_bsp.c` 用 LEDC：LOW_SPEED、8 bit、50 kHz、LEDC_SLOW_CLK_RC_FAST、TIMER_3、CHANNEL_1。
- 極性：`lcd_bl_pwm_bsp.h` 定義 `LCD_PWM_MODE_x = 0xff - x`，sketch 用 `lcd_bl_pwm_bsp_init(LCD_PWM_MODE_255)` 全亮，也就是 duty 0。
  結論：低電位有效，duty 0（腳位低）全亮、duty 255（腳位高）全暗。沒驅動時面板是亮的，和「浮接或低電位＝亮」一致。
- 實作：`board_backlight.cpp`（LEDC，專案內沒有別的 LEDC，所以沿用 TIMER_3／CHANNEL_1）。`display_off` 先關背光再 DISPOFF；`display_on` 先 DISPON 再開背光。
  `backlight_init` 初始 duty 0（開機不閃黑）。
- 深睡：`p_sleep` 睡前 `backlight_hold_for_sleep()`：關背光、LEDC idle level 設 1（腳位真的停在高電位，duty 255 還有 1/256 的低電位），
  `gpio_hold_en(GPIO8)` ＋ `gpio_deep_sleep_hold_en()`；醒來 `backlight_init` 先 `gpio_hold_dis` ＋ `gpio_deep_sleep_hold_dis` 再交給 LEDC。
- 這一輪沒有在真機驗證（板子在跑、不燒錄）；真機要看：閒置 2 分鐘後面板真的黑、碰一下會亮、深睡期間是黑的。

## 2026-11-19 面板讀回、重置時序與觸控 I2C 對齊官方

起因：面板從來沒被證實真的在顯示（QSPI 寫入沒有回應訊號，draw 不報錯不代表面板活著），觸控 0x3B 在 GPIO17/18 上所有階段都 NACK。

**對齊的官方範例**（aiken/esp32-s3-touch-lcd-3.49 `Examples/Arduino/10_LVGL_V9_Test`，2026-11-19 逐行核對過原始檔）：
- `lvgl_port.c` 第 231–236 行：硬體重置 RST(GPIO21) 先拉高 30 ms → 拉低 250 ms → 拉高 30 ms，再 `esp_lcd_panel_init`；`reset_gpio_num = -1` 且**沒有**呼叫 `esp_lcd_panel_reset`
  （reset 腳是 -1 時那個函式會送 SWRESET 0x01，資料手冊 §3.2.2.30：預設可能連觸控一起重置）。`pulse_reset()` 現在照這個時序，之後補到資料手冊 §4.1.2 的 200 ms；`esp_lcd_panel_reset` 已拿掉，`after-swreset` 探測階段隨之刪除。
  LCD init 指令一樣只有 0x11、0x29（各 100 ms）；io 是 spi_mode 3、40 MHz、lcd_cmd_bits 32、param 8、quad_mode（`AXS15231B_PANEL_IO_QSPI_CONFIG` 本來就是這組）。
- `i2c_bsp.c` 第 22–42 行：觸控 I2C 匯流排 `enable_internal_pullup = true`、`glitch_ignore_cnt = 7`、裝置 `scl_speed_hz = 300000`（我們原本用 400 kHz，已改 300 kHz）；
  讀觸控用 `i2c_master_transmit_receive`（重複起始，中間沒有 STOP）。匯流排的內部上拉與 glitch 7 我們本來就有（`board_touch.cpp`、`board_i2c.cpp` 的掃描／探測都是），這一輪只是用測試釘住。
  尚未對齊：Espressif `esp_lcd_touch` 驅動的觸控讀取是「寫 11 位元組、STOP、再讀」兩段，官方是一段 `transmit_receive`；位址現在連 ACK 都沒有，這一點等 0x3B 有回應再處理。

**面板讀回（`board_panel_read.cpp`、`panel_read_fmt.h`）**：
- 讀取框架：AXS15231B 資料手冊 V0.5 §4.4.2 Read Cycle Sequence（第 82–83 頁圖）：CS 拉低後主機在 D0 送 `{0x03, 0x00, <暫存器>, 0x00}`，晶片接著在 D1（DIN_SDA；腳位表：`cr_qspi_diomode=1` 預設時是 MISO）回資料，
  命令與資料之間沒有 dummy，CS 整段不放開。寫入是同一個框架、第一個位元組 0x02（Espressif 驅動 `tx_param`：`(0x02<<24)|(reg<<8)`），所以讀取指令字 = `(0x03<<24)|(reg<<8)`。
  Espressif 驅動檔頭有定義 `LCD_OPCODE_READ_CMD 0x0B` 但沒有用到；資料手冊寫 0x03，所以先用 0x03，整組沒回應時再試 0x0B＋1 個位元組 dummy（兩種的原始位元組都印）。
- IDF 5.5.2 `esp_lcd_panel_io_rx_param` 在 SPI panel io 上可用（`components/esp_lcd/spi/esp_lcd_panel_io_spi.c`：先 polling 送 32 位元命令並保持 CS，再 half-duplex 讀）。
  不另開 spi_device：同一支 CS 腳（GPIO9）不能同時掛兩個 SPI 裝置（移除任一個會把 CS 腳 `gpio_reset_pin`）。
- 時脈：資料手冊 §5.4.4 讀取的 TSCYCR（時脈週期）≥ 150 ns（≈ 6.6 MHz 以下）、讀的 CS 建立 ≥ 60 ns、保持 ≥ 65 ns；寫入的 40 MHz 讀不到。
  所以開機流程是：5 MHz io → 讀回 `after-reset`（尚未送任何指令）→ `esp_lcd_panel_init` → 讀回 `after-init` → 拆掉重建成 40 MHz 的寫入 io（面板狀態在晶片裡，不重新初始化）。
- 讀的暫存器與位元（資料手冊 §3.2.2.13–18）：RDDID 04h（4 個參數：製造商、驅動版本、驅動 ID、保留；指令表寫 3 個、內文寫 4 個）、RDDST 09h（4 個參數）、
  RDDPM 0Ah（D7 booster、D6 idle、D5 partial、D4 sleep out、D3 normal、D2 display on）、RDDMADCTL 0Bh（36h 的讀回）、RDDCOLMOD 0Ch（預設 0x55＝16 bit）。
- 判讀：全部位元組都是 0x00 或都是 0xFF＝`verdict=no-response`（晶片沒回應）；有回應且 RDDPM 為 sleep out＋display on＝`awake`；有回應但 sleep in 或 display off＝`asleep`。
- log 一律以 `panel-read stage=<after-reset|after-init> ` 開頭：`mode=…` 原始位元組、`decode:` 位元解讀、`verdict=` 結論。
- 沒有在真機驗證：不確定的點是資料出在 D1 而不是 D0（資料手冊圖上標 Slave D1，腳位表也是 D1＝MISO）、0x03 是否真的不需要 dummy、5 MHz 是否足夠；看第一輪 raw 行再決定。
