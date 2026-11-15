# 來源

這個目錄的檔案複製自電子紙產品專案（唯讀來源，沒有被修改）：

- repo：`~/Projects/esp32-s3-epaper-1.54`
- commit：`b8847e746acd4b16875f4bd8726a3339622694f9`
- 路徑：`components/board_epd154g/`

| 這裡的檔案 | 來源 | 改動 |
| --- | --- | --- |
| `epaper_port.c`、`epaper_port.h` | 同名（Waveshare 驅動，含產品專案的「SPI 初始化可重複」修正與 fast init） | 無（只加了來源註解） |
| `board_power.cpp`、`include/board_power.hpp` | 同名 | 無 |
| `board_display.cpp`、`include/board_display.hpp` | 同名 | 無 |
| `board_battery.cpp`、`include/board_battery.hpp` | 同名 | 無 |
| `board_i2c.cpp`、`include/board_i2c.hpp` | 同名 | 拿掉 PCF85063 RTC（`rtc_read`／`rtc_set`、BCD 工具、0x51 裝置，它們需要產品的 `app::Clock`）；只留匯流排與 SHTC3 |
| `board_buttons.cpp`、`include/board_buttons.hpp` | 同名 | 拿掉手勢分類器、按壓計數的 ISR 與 `wait_for_boot_tap`；留按鈕初始化、深睡喚醒的 pull-up 設定（`buttons_arm_wake`）、`boot_pressed()`／`pwr_pressed()`，並改成輪詢（不裝 ISR） |

沒有拿：語音（`board_voice*`、`board_speech`、`board_audio`）、OTA（`board_ota`）、remote log、runlog、設定、持久化、Wi-Fi（`board_wifi`，節點韌體自己有 Wi-Fi 與 NVS 的程式）。
重新同步時：先看來源 repo 這幾個檔案有沒有變，再手動合併，更新這個檔案裡的 commit。
