# 來源

這個目錄的驅動是全新手寫（不是從別的 repo 複製的），腳位與行為的依據：

- 腳位表：https://github.com/aiken/esp32-s3-touch-lcd-3.49 `Examples/ESP-IDF/10_LVGL_V9_Test/main/user_config.h`
  （V2／PCB Rev2.0：QSPI CS=9、PCLK=10、D0-D3=11-14；RST 用 GPIO21 手動脈衝；TE 不用；
  觸控 I2C SDA=17、SCL=18、位址 0x3B，不接中斷腳；背光 PWM 腳是 GPIO42 但 V2 不驅動）。
- 面板與觸控驅動：Component Manager 的 `espressif/esp_lcd_axs15231b`（QSPI＋I2C 觸控同一個包，
  用法見它的 readme：`AXS15231B_PANEL_IO_QSPI_CONFIG`、`esp_lcd_touch_new_i2c_axs15231b`）。
- 背光不驅動：同一個 repo 的 kids-calendar 實測（`lcd_bl_pwm_bsp` 有在但沒呼叫，用錯腳位螢幕直接黑屏）。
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
