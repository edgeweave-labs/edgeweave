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
