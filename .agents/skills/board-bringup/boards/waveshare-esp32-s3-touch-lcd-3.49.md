# Waveshare ESP32-S3-Touch-LCD-3.49（V2）實測資料

腳位與出處：`boards/waveshare-esp32-s3-touch-lcd-3.49.toml`（唯一來源，這裡不重抄）。
韌體平台層：`firmware/idf/lcd349/components/lcd_board/`，查證紀錄與撤回原因在同目錄的 `SOURCE.md`。
以下是 2026-11-19 在這塊實體板上量到、看到的事實。

## 身分

| 項目 | 值 |
| --- | --- |
| 版次 | V2（官方 repo `waveshareteam/ESP32-S3-Touch-LCD-3.49-V2`）。V1 repo 的資料不能用 |
| USB | `303a:1001` USB-Serial-JTAG，MAC 前綴 `28:84:85` |
| owner 的實測 repo | GitHub `edgeweave-labs/esp32-s3-touch-lcd-3.49`；Mac `~/Projects/esp32/esp32-s3-touch-lcd-3.49`（有未 commit 的改動，比 GitHub 新） |
| owner 的 SKILL | 上面那個 repo 的 `.agents/skills/esp32-s3-touchlcd349-dev/SKILL.md`（面板顯示的必要條件清單、擴充器只驅動兩條線、撤回紀錄） |

## 上電（最重要）

- **只插 USB 時面板不供電。** 這時任何韌體，包括官方 V1/V2、出廠 dump、owner 自己的韌體，都只會亮背光、沒有像素。
- **長按 PWR 開機。** 拔掉 USB 時長按 PWR，會先出現雜訊畫面，繼續按住才進入正常畫面。
- **按 RESET 會關掉背光。** 要再長按 PWR 才會回來。
- 韌體開機後要把 TCA9554 EXIO6（SYS_EN）拉高，當作電池鎖存，否則靠電池時一放開 PWR 就斷電。官方出貨韌體不驅動 SYS_EN，這條做法來自 owner 的實測。
- 結論：測顯示之前，先確認 owner 已經長按 PWR 開機。「只有背光」不能拿來判斷韌體對錯。

## 顯示能動的必要條件（全部都要）

和 owner 的 SKILL「whole list」一致，2026-11-19 已在真機看到測試圖與正式畫面：

1. 開機最早把 GPIO42 設成輸出、下拉、拉低（最亮），緊接著交給 LEDC 調光（50 kHz、8 bit、低電位有效，duty = 255 - round(level×255/100)）。GPIO8 不是背光，不要跑 PWM 在它上面。~~「之後不再碰、不要在任何腳上跑 PWM」~~ 撤回，見下方「已撤回」。
2. TCA9554（0x20）：TOUCH_INT 設輸入，只有 BL_EN（EXIO1）和 LCD_RST（EXIO5）設輸出。NS_MODE（EXIO7）不驅動。
3. 建好面板物件之後、`esp_lcd_panel_init` 之前，用 EXIO5 重置：高 30 ms、低 250 ms、高 30 ms。`reset_gpio_num=-1`，不呼叫 `esp_lcd_panel_reset`（它會送 SWRESET）。
4. `use_qspi_interface = 1`。漏掉的話驅動會默默改用 SPI，log 照樣顯示成功，但面板上沒有像素。
5. 初始化指令只送 `0x11`、`0x29`，各等 100 ms。驅動內建的序列最後有 `0x22`（全部像素關閉）。
6. RGB 順序、RGB565 位元組交換。
7. QSPI 模式不送 RASET：`y_start==0` 用 RAMWR，之後用 RAMWRC。所以每次都送整幀，用全寬的條帶從第 0 行依序往下送（我們用 64 行一條，內部 DMA 緩衝）。
8. 第一幀送完才打開 BL_EN（亮滅）；亮度走 GPIO42 的 PWM（契約能力 `display.backlight`，level 5–100，記在 RTC 變數、深睡醒來沿用）。~~「背光只有開和關，沒有調光」~~ 撤回，見下方。白底仍然刺眼，app 要依螢幕會不會自己發光選配色，也可以用調光壓低亮度。

面板驅動 `esp_lcd_axs15231b` 的 1.0.1 和 2.1.1 送像素的方式相同，我們鎖在 1.0.1，和 owner 的韌體一樣。

## 已撤回、不能再用

- GPIO21 當重置、GPIO8 當背光 PWM：這是 V1 的接法。在 V2 上，GPIO21 是 LCD_TE，GPIO8 是 TCA9554 的中斷腳。
- ~~「背光低電位有效，duty = 0xff - x」出自 aiken fork 和官方包裡沒被呼叫的 `lcd_bl_pwm_bsp`，所以 V2 沒有 PWM~~（2026-11-21 撤回）：極性和 `0xff - x` 在 V2 官方 repo 是真的。
  `[V2] waveshareteam/ESP32-S3-Touch-LCD-3.49-V2@1c157e6 ESP-IDF/09_LVGL_V8_Test lcd_bl_pwm_bsp.c`（`lcd_bl_pwm_bsp_init`／`setUpduty`，`EXAMPLE_PIN_NUM_BK_LIGHT = GPIO_NUM_42`），
  出貨韌體 `11_FactoryProgram/components/user_app/user_app.cpp` 的 `user_app_init` 和亮度滑桿也在呼叫它。舊結論只看了 `11_FactoryProgram/main/main.cpp`（它只做 `example_lcd_pwm_off_early` 拉低一次）。
  只有 aiken fork 的腳是 V1 的 GPIO8，那個才是錯的。教訓：查「官方有沒有做 X」要搜整個 repo，不要只看入口檔。
- 用 QSPI 讀回面板暫存器（0x03/0x0B 指令）判斷晶片死活：讀到全 0xFF，但讀取方式從沒驗證過，這不是證據。
- 「NS_MODE 決定 AXS15231B 的工作模式」：owner 已撤回，那條線其實是喇叭功放的使能。

## 觸控（未解）

- 0x3B 在 17/18 上每個階段都 NACK，匯流排上也掃不到任何裝置（外部上拉存在）。
- owner 自己的韌體在同一塊板子上一樣是 `touch_axs15231b_read_data: I2C write failed`，大約每 15 ms 一次。所以目前判斷不是 EdgeWeave 的問題。
- 還沒在「長按 PWR 開機、官方韌體能顯示」的狀態下確認觸控能不能用。下一步先做這個對照。

## 序列埠與燒錄

- `bin/weave device flash lcd349 --backup ~/.local/state/edgeweave/backups/lcd349-20261118-043257-a.bin --port <埠> --execute`。結尾的 hard reset 在這塊板子上會正常開機。
- 讀 log：pyserial `dtr=False, rts=False`。用 termios 直接開會拉動 DTR/RTS，板子會重開，有時停在 `waiting for download`。
- 要抓開機 log，先用 esptool `--before default_reset --after hard_reset chip_id` 重開，0.3 秒內開始讀。esptool 在 `~/.espressif/python_env/idf5.5_py3.14_env/bin/python -m esptool`，系統 python 沒有。
- 板子可能在 ttyACM0 和 ttyACM1 之間換來換去，用 glob 找。

## 對照用的韌體（都是 0600，含機密的不要外傳）

| 檔案 | 內容 | 分區（NVS 都在 0x9000，24K） |
| --- | --- | --- |
| `~/.local/state/edgeweave/backups/lcd349-20261118-043257-a.bin` | 接手時板子上的 owner 韌體 `lcd349`（2026-09-02 build）的完整 dump | ota_0 0x20000（4M）、ota_1、storage 0x820000 |
| `~/.local/state/edgeweave/backups/lcd349-waveshare-factory-2026-08-22.bin` | Waveshare 出廠完整 dump（sha256 `57075ade…e7ae`，和 owner 的 SKILL 記錄一致） | factory 0x10000（8M） |
| 官方 V2 repo 的 `Firmware/ESP32-S3-Touch-LCD-3.49-V2.bin` | 合併映像（從 0x0 開始） | factory 0x10000（8M） |

要保留 NVS（BLE bond）時，只寫 `[0x0, 0x9000)` 和 `[0xF000, 結尾)` 這兩段：

```
dd if=<img> of=low.bin  bs=4096 count=9
dd if=<img> of=high.bin bs=4096 skip=15 [count=<到 app 結尾的 4K 塊數>]
python -m esptool --chip esp32s3 --port <埠> --before default_reset --after hard_reset \
  write_flash 0x0 low.bin 0xF000 high.bin
```

序列埠被別的程式開著時，esptool 會中途失敗（`The chip stopped responding`）。燒錄前先關掉所有讀 log 的程式。
