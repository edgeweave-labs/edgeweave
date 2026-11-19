# 來源

這個目錄的驅動是全新手寫（不是從別的 repo 複製的）。板子是 **Waveshare ESP32-S3-Touch-LCD-3.49 V2**
（owner 的 SKILL.md「Which board this is」：絲印 Rev1.1、2026-06-08 後出貨；V1→V2 改了四件事：TP_INT 引出、充電電流、
**LCD_TE 與 LCD_RESET 對調 IO、LCD_BL 與 EXIO_INT 對調 IO**）。**不同版次的資料不能混用**：只拿 V2 的。

## 唯一依據（2026-11-19 逐檔打開核對）

1. **V2 官方 repo**：https://github.com/waveshareteam/ESP32-S3-Touch-LCD-3.49-V2（commit `1c157e6`，2026-06-09），
   `ESP-IDF/11_FactoryProgram/`＝這塊板子出貨時跑的韌體：
   - `main/user_config.h`：腳位表（CS 9、PCLK 10、DATA0-3 11-14、TE 21、**LCD_RST -1**、**BK_LIGHT 42**、系統 I2C SDA 47／SCL 48、觸控 I2C SDA 17／SCL 18、
     觸控位址 0x3b、EXIO_INT 8、TCA9554 位元表 TOUCH_INT 0／BL_EN 1／IMU_INT 2,3／RTC_INT 4／LCD_RST 5／SYS_EN 6／NS_MODE 7）。
     （該檔的註解把 GPIO0／8／4／16 寫成 “from V1.1 schematic”，但數值與 owner 的實測一致，且 GPIO8＝EXIO_INT 與 V2 的改版說明相符，所以採用。）
   - `main/main.cpp`：`example_lcd_pwm_off_early`（GPIO42 輸出＋下拉、拉低一次）、`example_lcd_exio_init`（TOUCH_INT 輸入，BL_EN｜LCD_RST 輸出，BL_EN 0、LCD_RST 1）、
     `example_lcd_reset`（EXIO5：高 30 ms、低 250 ms、高 30 ms）、`example_lcd_backlight_set`（BL_EN on/off，第一幀畫好後才開）、
     `lcd_init_cmds`（只有 0x11、0x29，各 100 ms）、`use_qspi_interface = 1`、`reset_gpio_num = -1`、`LCD_RGB_ELEMENT_ORDER_RGB`、
     flush 把整幀分成 64 行一條、每條複製進內部 DMA 緩衝再 `esp_lcd_panel_draw_bitmap`。
   - `components/i2c_bsp/i2c_bsp.c`：系統匯流排 I2C_NUM_0（SCL 48／SDA 47），觸控匯流排 I2C_NUM_1（SCL 18／SDA 17），都是內部上拉、glitch 7；裝置 300 kHz。
2. **owner 在這塊實體板上實測過的參考**：https://github.com/edgeweave-labs/esp32-s3-touch-lcd-3.49
   （`board_lcd349/board_pins.h`、`display.c`、`expander.c`、`.agents/skills/esp32-s3-touchlcd349-dev/SKILL.md`）。
   用途是交叉核對和撤回紀錄；上面 V2 官方韌體沒寫、而 owner 在真機量到的只有 `SYS_EN`（電池鎖存，見下）。
   腳位與官方 V2 逐條核對過，一致。
3. 面板與觸控驅動：Component Manager 的 `espressif/esp_lcd_axs15231b`（鎖 1.0.1，和 owner 的 repo 同版；2026-11-19 從 >=2.0.0（實際 2.1.1）改回，
   原因是真機上 2.1.1 背光亮、有 `send init commands success` 卻沒畫面，而 1.0.1 在 owner 的韌體上能顯示。
   讀碼比對兩版：初始化、tx_param、tx_color、draw_bitmap 的像素路徑完全相同，差別只在 2.x 會把 tx_color 的錯誤傳回 draw_bitmap、
   多了 MIPI-DSI 路徑、`rgb_ele_order`（1.0.1 叫 `color_space`，同一個 union 欄位）；
   1.0.1 的 `ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG_EX` 巨集參數名撞到欄位名編不過，board_touch.cpp 改用 `_CONFIG()` 再自己填 scl_speed_hz）。TCA9554：`espressif/esp_io_expander_tca9554`（^2.0.1，實際 2.0.3；owner 的 repo 同款）。

腳位表與出處行號的機器可讀版在 `boards/waveshare-esp32-s3-touch-lcd-3.49.toml`（每個 `[pins.*]` 標了 `[V2]`／`[B]`），
tests/test_v2_bringup.py 核對韌體常數與它一致。

## 開機流程（與 V2 官方／owner 的 repo 一致）

`app_main`：`i2c_init`（系統匯流排 I2C_NUM_0、47/48）→ `expander_init`（TCA9554 0x20）→ `SYS_EN` 拉高 → NVS → `display_init`：
1. GPIO42 輸出＋下拉、拉低，只這一次，之後不碰；沒有 PWM。
2. QSPI 匯流排（SPI3_HOST，40 MHz）、panel io、面板物件（`reset_gpio_num = -1`）。
3. 面板重置：TCA9554 EXIO5，高 30 ms → 低 250 ms → 高 30 ms；不呼叫 `esp_lcd_panel_reset`（它會改送 SWRESET）。
4. `esp_lcd_panel_init`：只送 0x11（SLPOUT）、0x29（DISPON），各 100 ms。
5. 把面板清成黑（EdgeWeave 加的一步：節點開機到第一幀可能要數秒，不清的話背光一亮就是面板記憶體的雜訊；官方也是第一幀畫好才開背光）。
6. `display_on`：DISPON 再 BL_EN 拉高。`display_off`：BL_EN 拉低再 DISPOFF。深睡前 BL_EN 拉低（TCA9554 深睡時仍有電，狀態保留，不需要 GPIO hold）。

TCA9554 開機輸出遮罩只有 BL_EN（EXIO1）和 LCD_RST（EXIO5），TOUCH_INT（EXIO0）輸入；不驅動 NS_MODE（EXIO7，喇叭功放）。
`SYS_EN`（EXIO6）是電池鎖存：官方出貨韌體沒有驅動它，owner 的 repo 在擴充器就緒後立刻拉高（在真機靠電池時量到：沒有這一寫，板子只在按住 PWR 時活著），這裡照抄理由與時機。沒有關機路徑。
RGB565 位元組交換：`rgb565()` 存進條緩衝時就交換（官方 lv_conf 的 `LV_COLOR_16_SWAP` 同義）。
送畫面：全寬、64 行一條、由上而下連續，每條複製進內部 DMA RAM（官方 `LVGL_DMA_BUFF_LEN = 172*64*2`）。

## 已撤回（不要再用，原因寫在這裡，免得下一個人重新推導一次）

- ~~面板重置＝GPIO21（R27 0R、「RST 用 GPIO21 手動脈衝」）。~~ 出處是 aiken fork 的 `10_LVGL_V9_Test` 與未標版次的 Waveshare wiki 原理圖，那是 **V1** 的接法。
  V2 把 LCD_TE 與 LCD_RESET 對調：GPIO21 是 **LCD_TE**，重置在 **TCA9554 EXIO5**（V2 官方 `EXAMPLE_PIN_NUM_LCD_TE = GPIO_NUM_21`、`EXAMPLE_PIN_NUM_LCD_RST = -1`）。
  拉 GPIO21 等於對 TE 腳亂驅動，面板完全沒被重置。
- ~~背光＝GPIO8，LEDC PWM 50 kHz／8 bit、低電位有效、duty 0 全亮、`0xff - x`。~~ 同樣是 V1 接法。V2 的 **GPIO8 是 TCA9554 的中斷腳（EXIO_INT）**，不是背光。
  `0xff - x` 來自 V2 官方包裡 `components/lcd_bl_pwm_bsp/` 的範例，但 11_FactoryProgram 的 `main.cpp` 從不呼叫它；背光是 BL_EN（EXIO1）的 on/off，GPIO42 只被拉低一次
  （owner 的 SKILL.md 2026-08-24 也撤回過同一個 `0xff - level` 解讀）。拿掉了 `board_backlight.cpp` 的 LEDC 與 GPIO8 hold／深睡 hold。
- ~~「TCA9554 一律不碰（動 EXIO1 會殺背光）」（Techpad 的紀錄）。~~ 官方和 owner 的 repo 都用 EXIO1 當背光電源、EXIO5 當重置；沒有它們就沒有背光也沒有重置。
- ~~QSPI 面板讀回診斷（`board_panel_read.cpp`：RDDID／RDDPM…，5 MHz io、0x03／0x0B 讀框架）。~~ 讀回全 0xFF，而讀取方式（資料出在 D1、有沒有 dummy）從沒被證實過；
  它只證明「讀的方式沒驗證」，不能當面板沒活著的證據。整組（含 `panel_read_fmt.h`、`after-reset`／`after-init` 階段、拆掉重建 io）已移除，不在開機路徑上。
- ~~`after-gpio21-reset` 的 I2C 探測階段。~~ 隨 GPIO21 重置一起作廢；`boot` 與 `after-panel-init` 兩個只讀探測保留。
- ~~開機 I2C 掃描 47/48 與 48/47 的獨立匯流排。~~ 系統匯流排現在常駐（I2C_NUM_0），另開一條在同一對腳上會搶走 TCA9554 的腳位路由；改由 `i2c_scan_system` 在常駐匯流排上掃。
- ~~觸控 I2C 用 I2C_NUM_0。~~ 改 I2C_NUM_1（V2 官方：系統 NUM_0、觸控 NUM_1）。觸控邏輯本身不動；觸控 0x3B 在 owner 的韌體上同樣 I2C 失敗，這次不處理。
- ~~重置後再補 200 ms 才送 SLPOUT（資料手冊 §4.1.2）。~~ 官方時序是高 30／低 250／高 30 後直接 init；照官方，不加。

## 沒拿

LVGL（EdgeWeave 的場景是自己的宣告式格式，走 `scene/` 渲染器，不經 LVGL）、語音／IMU／RTC／SD（Touch Bar 用不到）、OTA 以外的產品功能。
電池 ADC1_CH3（GPIO4）、BOOT＝GPIO0：官方 `user_config.h` 的 `EXAMPLE_PIN_NUM_BAT_ADC`／`EXAMPLE_PIN_NUM_BOOT0`。

## 沒在真機驗證（板子在跑，這一輪不燒錄）

預期序列埠要看到（照順序）：
```
exio: tca9554 ready (outputs: BL_EN=EXIO1 LCD_RST=EXIO5, input: TOUCH_INT=EXIO0)
edgeweave: SYS_EN held
i2c: i2c scan sda=47 scl=48: 0x18 0x20 0x40 0x51 0x6b
backlight: gpio42 held low (output, pull-down); brightness is BL_EN on/off only
lcd: panel reset through EXIO5 (high 30, low 250, high 30 ms)
lcd_panel.axs15231b: send init commands success
lcd: panel up, 172x640, backlight BL_EN on
```
風險：`esp_io_expander_new_i2c_tca9554` 建立時會把整顆擴充器重設成輸入、輸出暫存器全 1，所以軟體重置或深睡醒來時 SYS_EN 會短暫放開、BL_EN 會短暫（毫秒）拉高，之後才被我們寫回；
owner 的 repo 同款驅動同樣如此（它沒有深睡）。靠電池並用深睡時要在真機看有沒有掉電。
