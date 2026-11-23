# 來源（Metalio E-Ink 4 板子層）

這個元件的驅動層級程式**沿用原廠開源韌體**，不是從別的 repo 或第三方 fork 推論：

- 原廠：`https://github.com/CloudZao/Metalio-E-INK4` @ `d12f481f4a42420634bb56a928f3959a977367d4`（2026-10-13，v2.0.63），授權 **MIT**（Copyright (c) 2026 CloudZao；全文在本資料夾 `LICENSE-CloudZao`）。
  owner 這台跑的是 v2.0.65（比公開 repo 新）；行為以實機為準：[DEV] 原廠開機 log（`~/Projects/maintainer/out/metalio-e-ink4/factory-boot.log`，含私人資訊，只讀、不進 repo）逐項對照。
- 沿用的是**驅動層**（SSD1677、LUT、TCA9555 流程、CST816S、BQ27220、CX25601N、上電順序、I2C 恢復、震動）。**不沿用**原廠的 Application、LVGL、畫面、雲端、PowerPolicy 上層邏輯（那是它肥的地方）。
- 版權聲明：下表「原廠檔案」的檔案，凡是整份或實質複製／改寫進來的，保留原作者版權（本資料夾 `LICENSE-CloudZao`，改寫過的檔頭有一行說明）。
  **注意**：原廠的 `esp_lcd_panel_ssd1677.c`／`.h`、`esp_lcd_ssd1677_commands.h`、三個 LUT 標頭檔頭寫的是 `SPDX-FileCopyrightText: 2026`／`SPDX-License-Identifier: Apache-2.0`，
  而原廠 repo 的 LICENSE 是 MIT（CloudZao）。兩者不一致；這裡兩個授權都照實記錄，LUT 標頭原封不動（含原檔頭），改寫的 `ssd1677.c` 在檔頭註記來源。要公開散布前請 owner 或作者釐清。
- 代號：[CZ]＝原廠開源韌體 d12f481；[DEV]＝owner 這台的實機紀錄（2026-11-23）。

## 檔案對照

| 這裡的檔案 | 原廠檔案（d12f481 的路徑） | 做法 |
| --- | --- | --- |
| `epd_lut_fastupdate.h`、`epd_lut_partial.h` | `main/display/LUT/epd_lut_fastupdate.h`、`epd_lut_partial.h` | **逐位元組複製**（含原檔頭與不用的備選）。sha256：`610ccd19efeaa29201e6787a4363a345fd3e0b49c034769613e5080a213e6f37`（fastupdate）、`66faab4e3265651ec183eadc758e29f6a0bf5b89bf555f2e758f9c9581454f4b`（partial）；`tests/test_metalio_board.py` 釘住。沒有複製 `epd_lut_4gray.h`（見偏差 13） |
| `ssd1677.c`、`ssd1677.h` | `main/boards/metalio-e-ink-4/display/esp_lcd_panel_ssd1677.c`（sha256 `b266ea55a31e76e17809a32d967dfa143137581a1480dd4de9f83adb7d96576b`）、`esp_lcd_ssd1677_commands.h`（`f4925e94460f3dfd0b1c3579dcd1c94f7902252ad5e0d7c4b1ab7ea6ba127d96`）、`metalio_epd.cc` | 流程與位元組照抄；去掉 esp_lcd_panel 外殼與 LVGL 部分，加 BUSY 逾時 |
| `metalio_logic.c`（SSD1677 序列表、RAM 視窗、LUT 暫存器） | 同上（`epaper_panel_init`、`epaper_set_ram_area`、`epaper_panel_load_lut`） | 抽成純函式，主機上測；`SSD1677_EPD_OPT_PATH＝0`、booster 檔位 2 |
| `metalio_logic.c`（旋轉） | `main/display/display_orient.cc`（portrait：px＝ly、py＝ph－1－lx）、`main/display/lv_adapter_display.cc`（`OverlayDirty`、`BlitA2i1ToPanelFb`） | 純函式；`DISPLAY_MIRROR_X／Y＝false`（`config.h`）、觸控原生直向、`ROTATE_270` 的結論寫在偏差 15 |
| `metalio_logic.c`（觸控分類） | `main/boards/metalio-e-ink-4/config.h`（`TOUCH_VK_*`）、`lv_adapter_display.cc`（`HitVirtualKey`、`TouchFeedHandleSample`） | 虛擬鍵座標照抄；比對方式不同（偏差 6） |
| `metalio_logic.c`（電量） | `main/boards/common/power/bq27220_gauge.cc`（`kBatteryEmptyV／FullV`）、`docs/battery-soc-and-charge.md` | 線性表照抄，顯示層濾波不抄（偏差 16） |
| `board_power.cpp` | `metalio_e_ink_4_board.cc`（建構子順序）、`bus/metalio_io_expander.cc`、`main/boards/common/bus/IOExpander.hpp`（腳位與 `beginImpl`）、`display/metalio_touch.c`（`metalio_touch_hw_reset_power_on`）、`input/metalio_vibe.cc`、`periph/metalio_board_periph.cc`（SD DAT3 上拉、CX25601N 初始化呼叫）、`power/bq27220_gauge.cc` | 順序、數值、延遲照抄 |
| `tca9555.cpp` | `IOExpander.hpp` 的 `beginImpl`（20 ms、10 次嘗試、30×i ms 退避、`i2c_master_bus_reset`、probe 100 ms、輸入快取 20 ms、失敗冷卻 200 ms）；Espressif `esp_io_expander_tca95xx_16bit` 2.x 的暫存器流程 | 自寫（不拉元件），流程照抄（偏差 1–3） |
| `board_i2c.cpp` | `bus/metalio_i2c_bus.cc`（`RecoverPins`、`I2C_NUM_0`、glitch 7、內部上拉） | 照抄；失敗不 abort（偏差 4） |
| `charger.cpp` | `main/boards/common/power/cx25601n.h`、`cx25601n.cc`（暫存器、`hw_init_defaults`、私有解鎖、`charger_vreg_task`、`kick_recharge`、欠壓 BATFET shutdown） | 逐項照抄，去掉 OTG、浅睡掛起、PowerPolicy 探針（偏差 17） |
| `board_touch.cpp` | `display/metalio_touch.c`、Espressif `esp_lcd_touch_cst816s` 1.x（暫存器 `0x02` 讀 5 byte、ID `0xA7`）、`lv_adapter_display.cc` 的 `TouchFeedTask`（10 ms） | 自寫（不拉元件）（偏差 5） |
| `board_keys.cpp` | `input/metalio_buttons.cc`、`IOExpander.hpp`（音量鍵讀取） | 腳位照抄；按鍵時序是 EdgeWeave 的（偏差 8） |
| `board_display.cpp` | `display/metalio_epd.cc`、`display/metalio_display_setup.cc` | 順序照抄 |
| `include/metalio_pins.h` | `main/boards/metalio-e-ink-4/config.h`、`README.md` §7 | 逐項照抄 `boards/metalio-e-ink4.toml`，測試核對 |

## 和原廠不同的地方

格式：原廠怎麼做／我們改成什麼／為什麼。**沒有理由就不改**；以下每一項都有理由。

| # | 項目 | 原廠怎麼做 | 我們改成什麼 | 為什麼 |
| --- | --- | --- | --- | --- |
| 1 | TCA9555 的函式庫 | Espressif 元件 `esp_io_expander_tca95xx_16bit ^2.0.0`＋`esp_io_expander` 包一層 `IOExpander` 單例 | 自寫 `tca9555.cpp`，暫存器流程相同（輸出 `0x02／0x03`、方向 `0x06／0x07`、輸入 `0x00／0x01`、400 kHz、`dir_out_bit_zero`） | 要控制第一個寫入的內容與順序（偏差 2）、每次操作要有逾時（偏差 3）；也不依賴建置時連線下載元件 |
| 2 | TCA9555 上電寫入順序 | 元件 `reset()` 先寫方向 `0xFFFF`、再寫輸出 `0xFFFF`，之後分兩次改方向，再逐腳 `setLevel`；輸出鎖存 `0xFFFF` 期間 PA、PA_SWITCH 短暫為高約數毫秒 | **第一個寫入就是輸出鎖存 `0xFFED`**（USB_MUX_SEL、MAIN_PWR、SCREEN_SOCKET_PWR、TOUCH_RST、PWR_KEY 高；PA、PA_SWITCH 低），再寫方向 `0xF58C`（輸出遮罩 `0x0a73`、輸入 `0x1180`，和原廠開機 log 相同）；其後的 `MAIN_PWR → SCREEN_SOCKET_PWR → PA_SWITCH 低 → PA 低 → PWR_KEY 高 → USB_MUX 高 → 觸控複位` 照原廠 | 計畫要求 USB_MUX_SEL 在板子 init 的第一個 TCA9555 寫入就設高（燒錄口不能被切走）；終態逐位元和原廠相同，只少了 PA 的短暫誤開 |
| 3 | TCA9555 的 I2C 逾時 | 元件的讀寫用 1000 ms（原廠自己的註解：偶發「卡滿 I2C_TIMEOUT(1s)」）；只有 probe 用 100 ms | 所有操作 100 ms（和原廠自己的 probe 同值）；連續失敗計入匯流排恢復（偏差 4） | 要求每次 I2C 都有短逾時；100 ms 是一次 3 byte 傳輸（約 0.1 ms）的上千倍餘裕 |
| 4 | I2C 匯流排建立與恢復 | `ESP_ERROR_CHECK(i2c_new_master_bus)`，失敗會 abort；TCA 失敗時重建匯流排重試一次 | `i2c_open()` 失敗回 false、不 abort；TCA 失敗時重建匯流排重試一次（照抄）；另加「連續 5 次失敗就 `i2c_master_bus_reset`，至少隔 500 ms 一次」的恢復計數 | 要求匯流排恢復、讀不到晶片不當機 |
| 5 | CST816S 的函式庫 | Espressif 元件 `esp_lcd_touch_cst816s ^1.0.6`＋`esp_lcd_panel_io_i2c`（讀取沒有逾時）、`esp_lcd_touch` | 自寫 `board_touch.cpp`：probe 200 ms、建 device 400 kHz、讀 ID 暫存器 `0xA7` 並印「IC id」、每次讀暫存器 `0x02` 起 5 byte（點數、x 高 4 位元、x 低、y 高 4 位元、y 低）；讀取逾時 50 ms | 暫存器流程相同；要有逾時、讀不到不當機、不依賴元件下載。晶片的 NACK（睡著時）不計入匯流排恢復，只有逾時才計 |
| 6 | 蓋板虛擬鍵的比對 | `HitVirtualKey`：x、y **恰好等於** (80,900)、(240,900)、(400,900) 才算鍵；其他落在面板外（y≥800）的點照一般觸控交給 LVGL（座標在螢幕外，等於被忽略） | y≥800 的點依 x **最近的鍵**（80／240／400；平手取較小的 x）；x 越界或 y 超過晶片 12 bit 上限才是無效 | 計畫的檢查重點：y≥800 不能當成觸控事件送出，也不能被丟掉。恰好相等的點行為和原廠完全相同；多出來的只是容許晶片回報偏一格 |
| 7 | 虛擬鍵的事件 | LVGL 觸控虛擬鍵：按下震動、可長按鍵 500 ms（`kBootLongPressMs`）達成長按、各頁面自己的 click／long／pressUp 處理 | 和實體鍵同一套狀態機：去彈跳 30 ms、按住 800 ms 發一次 long、放開發 up、沒發過 long 就再發 click；沒有觸覺回饋 | EdgeWeave 的 `input.button` 語意（和 e1002 同一套）；觸覺回饋不在第一波 |
| 8 | 實體鍵（BOOT、音量） | `iot_button` 元件（長按 BOOT 500 ms、POWER 另有待機／關機產品邏輯）；音量鍵走 TCA9555 輪詢 | 輸入任務每 10 ms 取樣 BOOT（GPIO0）與音量鍵（TCA9555 P0.7／P1.0，低有效），EdgeWeave 的狀態機；**POWER（GPIO3）不碰**（系統保留，不送給 node_core） | 按鍵時序是 EdgeWeave 契約的；POWER 由電源 IC 處理短按／長按 |
| 9 | SSD1677 的程式結構與局刷等待 | `esp_lcd_panel_t` 外殼＋LVGL adapter 的 flush 回呼；局刷啟動後（掛 BUSY 下降沿 ISR）立刻返回，LVGL 繼續讀觸控，下次寫屏前才排空 | 直接函式（`ssd1677_present_full／partial`），**不掛 BUSY ISR**；局刷也輪詢 BUSY 到完成才返回 | node_core 的 `display_present` 是阻塞契約；輸入由獨立任務取樣，刷新期間事件照常進佇列 |
| 10 | BUSY 等待 | 無限迴圈 `while (gpio_get_level(BUSY)) vTaskDelay(1)`，之後 `esp_rom_delay_us(100)` | 同樣的輪詢與 100 µs，但有上限：重置／載 LUT 3 秒、整頁 10 秒、局刷 5 秒、寫入前確認閒 5 秒；逾時記 `ESP_LOGE`、回 `ESP_ERR_TIMEOUT`、累計次數；失敗後下一次刷新從硬體重置＋初始化重來，而且一定整頁 | 要求 BUSY 等待有上限、不卡死。面板沒電或沒接時原廠會永遠卡住 |
| 11 | 局刷的寫入範圍 | `DrawPartialDirty`：整幀只寫 0x24、RAM 視窗是整個面板；髒矩形只用在 LVGL 擴張區域 | 一樣整幀寫 0x24；`node_present.rect` 只用來印 log，不開 RAM 視窗 | 照抄原廠（局刷靠 ping-pong 保留上一幀，LUT 只動有變的像素）。要不要開視窗省 SPI 時間等真機量過再說 |
| 12 | 局刷幾次之後整頁 | `kPartialsPerFull＝15`（LVGL 的 EpdFlushCtx） | node_core 的 `partial_max`（boards toml，初值 4）＋`partial_clean`；板子只做「第一次、上一次失敗、重新初始化之後」強制整頁 | 決策是 node_core 的事（DESIGN 4.6），板子不重複；初值待真機看殘影調 |
| 13 | 4 灰階、快速全刷、待機／關機刷新、面板深睡、面板電源開關 | 有：`epd_lut_4gray.h`、`REFRESH_GRAY`（0xCC）、`REFRESH_FULL_FAST`（0xD7，寫 0x1A 0x6A）、`STANDBY`、`disp_on_off`（0x22 0xE0／0x83）、`epaper_panel_deep_sleep`（0x10 0x01） | **這一波沒有**（場景只有白／黑兩色；沒有電源三段與關機畫面） | 不在第一波範圍；面板開機後一直處在正常模式（BUSY 閒時耗電極低），要進深睡等電源三段那一波再做 |
| 14 | 面板緩衝區 | 內部 DMA 緩衝 48,000 bytes，PSRAM 來源先 `memcpy` 進去再送（原廠註解：PSRAM 直接 DMA 易丟資料／鬼影） | 同一塊 48,000 bytes 內部 DMA 緩衝，但旋轉直接寫進它（`ml_idx_to_panel`），少一次 48 KB 的 memcpy | 緩衝大小與位置一樣；少一份 PSRAM 中間緩衝 |
| 15 | 旋轉的時機與位置 | LVGL `ROTATE_0`，邏輯→面板由 `DisplayUi`／`OverlayDirty` 對髒區域逐像素做（portrait：px＝ly、py＝479－lx）；`BlitA2i1ToPanelFb` 註解寫「adapter ROTATE_270」，兩者換算相同 | 每次 present 對整個 480×800 畫面做一次（`ml_idx_to_panel`，palette 索引→1 bpp 並旋轉一趟），公式相同 | 場景渲染器出整張畫面；整幀轉換最簡單，主機上有四角與全圖測試。耗時待真機量（log 的 `rotate_ms`） |
| 16 | 電量顯示 | `GetBatteryLevel`：線性（3300→0、4330→100）＋60 點滑動平均＋單向步進（約 30 秒 ±1%）＋≥4330 mV 連續 30 秒才允許 100%（否則 99）＋≥4280 mV 的 100% 滯回＋充放電旗標 | `ml_bq27220_soc`：同一條線性表（夾在 0–100）；`sense.battery` 回報電壓 mV 與這個百分比，不做濾波與步進 | 濾波與步進是原廠 UI 的顯示層；Hub 端要平滑自己做，電壓一併提供 |
| 17 | 充電 IC | `hw_init_defaults`＋板級 `Settings("charge").ichg_ma`（預設 1000，只認 500／1000）；有 OTG、浅睡掛起、PowerPolicy 的 `lp_probe` | 照抄初始化序列與維護任務；充電電流用 Kconfig `METALIO_CHARGE_ICHG_MA`（預設 1000，範圍 500–1000）；去掉 OTG、浅睡掛起、探針 | SPEC 寫的 500 mA 是晶片 init 預設，被原廠板級覆蓋成 1000；用原廠實際行為。後面三樣不在第一波 |
| 18 | 這一波不做的周邊 | PCF8563（開機把 RTC 時間套到系統）、SC7A20H、藍牙音訊 UART2（預設模式 1）、microSD 掛載與 USB 隨身碟、4G NT26、麥克風／喇叭／PA 政策、UVC 鏡頭、`PowerPolicy`（閒置待機、浅睡、LP 關機、欠壓鎖定）、Wi-Fi 配網、雲端 | 都沒有。腳位保持開機預設；SD DAT3（GPIO46）仍設輸入＋上拉保持高；PA 與 PA_SWITCH 開機為低 | SPEC-METALIO 第一波只做開機、顯示、觸控、按鍵、電量、OTA。時間靠 Hub，沒有 RTC |
| 19 | console 與電源管理設定 | `CONFIG_ESP_CONSOLE_NONE`＋次要 USB-Serial/JTAG；`CONFIG_PM_ENABLE`、浅睡、CPU 動態調頻 | console 走 USB-Serial/JTAG（主要）；沒有 PM、不浅睡、CPU 固定 240 MHz | log 要能經 USB 讀；電源三段是之後的計畫 |
| 20 | 分區表 | `ota_0`／`ota_1` 各 5 MB（0x80000、0x580000）、`otadata` 在 0xd000，另有 `model`、`resources`、`font_data` | 計畫的新表：`factory` 3 MB（0x20000）、`ota_0／ota_1` 各 3.5 MB、`fbstore`、`sys`（FAT，這一波不掛載）、`coredump`；`otadata` 在 0x10000 | 有 factory 救援槽與 Molt OTA；原廠整份 flash 已備份（`factory-flash-16MB.bin`），可整份還原 |
| 21 | I2C 單次逾時（電量計） | `bq27220_gauge.cc`：讀暫存器逾時 50 ms（`kI2cTimeoutMs`），失敗就當這一次沒讀到、不重試；連續失敗每 10 次記一次 W（`++consecutive_err_ % 10 == 1`）。原廠沒有處理「flash 寫入期間」這件事（沒有 OTA 寫入同時讀電量的路徑） | 逾時（ESP_ERR_TIMEOUT）重試**一次**（`ml_i2c_should_retry`，上限 `ML_I2C_RETRY_MAX＝1`）才算一次失敗；NACK 與其他錯誤不重試；重試成功不記 W、不累計匯流排恢復計數；逾時值維持 50 ms（和原廠同值，TCA9555 等其他晶片維持 100 ms）。整次讀取最多 100 ms，在電量計鎖之內 | 真機資料（v0.2.0，2026-11-24）：OTA 開始寫入後約 2 秒出現 `BQ27220 read reg 0x0c failed: ESP_ERR_TIMEOUT (consecutive 1)`，下一次讀就好。flash 擦寫時 cache 關閉，I2C 驅動的等待來不及醒來，逾時是這個時段的預期現象，不是晶片或匯流排壞了（**這個成因是推論，沒有在真機量到，見「還沒在真機驗過」15**）。不拉長逾時：電量計鎖同時被充電維護任務與主迴圈用，逾時拉長只會讓它們一起等，而且 4 KB 擦除（約 45 ms）到 64 KB 區塊擦除（約數百 ms）怎麼拉都蓋不完；單次逾時算失敗又會把連續失敗計數推向 5 次的匯流排重設（對一條其實健康的匯流排做 `i2c_master_bus_reset`，風險比一次漏讀大） |

## 還沒在真機驗過

燒錄、OTA、讀序列埠都由主控者做；寫手只編譯與跑主機測試。下面每一條都**沒有**真機證據：

1. 整個映像能不能開機：QIO 80 MHz flash、octal 80 MHz PSRAM、240 MHz、brownout 等級 7 是照原廠 sdkconfig 設的，沒有在這台上跑過。
2. **直向方向**：場景是不是不鏡像、不轉錯；開機測試圖（四角 L 形臂長 160／120／80／40、左上有方塊、`TL／TR／BL／BR`、`TOP`、`EdgeWeave`）就是為了讓人眼一次看出。方向來自原廠 `display_orient.cc` 與 `DISPLAY_MIRROR_X／Y＝false`，但原廠自己的 `ROTATE_270` 註解與 `portrait` 公式要真機對一次。
3. **觸控座標**：直向 480×800 是否原樣（identity）、四個角點選；`cfg.touch_calibration＝0`，如果真機是鏡像，要在板子層修，而不是靠 3.49 的預設校準。
4. **中鍵與右鍵順序**：`next`＝x 240、`prev`＝x 400 照原廠 `config.h` 註解；SPEC 記載原廠說明圖相反，真機按一次才知道。
5. SSD1677：初始化後第一次整頁是否正常（含我們的 TCA 寫入順序和 PA 沒有短暫開啟）；局刷殘影、`partial_max＝4` 是否合適；`busy_ms` 實際值（log 每次刷新印 `epd refresh mode=… busy_ms=… rotate_ms=… total_ms=…`）；ping-pong 在我們「局刷前先寫邊框 0x80」的順序下局刷是否乾淨。
6. 局刷 LUT 與 fast LUT 切換之後的畫面（原廠在 LVGL 裡這樣用，但沒有人在這個流程下看過）。
7. CST816S：自動睡眠時讀暫存器會不會 NACK（原廠 `touch_feed` 每 10 ms 讀，沒有看到這個問題，但我們沒有真機驗）；`IC id: 0` 是否照原廠 log 出現；讀取逾時 50 ms 夠不夠。
8. BQ27220：電壓讀數（原廠 log 4362 mV）、電流符號、`sense.battery` 回報；CX25601N 初始化後是否在充電、ICHG 1000 mA 是否合適、欠壓 BATFET shutdown 路徑（只在電壓 ≤ 3100 mV 且無輸入時觸發，沒有安全地測過）。
9. 音量鍵（TCA9555 輸入）與 BOOT（側鍵）的事件、長按 800 ms；虛擬鍵的 click／long。
10. 24 小時穩定：期間不得重開機、不得卡住，log 裡沒有 I2C 或 BUSY 逾時（計畫的真機驗收項目；log 有 `i2c: … resetting the bus` 就是匯流排恢復動過）。
11. 震動馬達開機短震一次（35 ms）。
12. Wi-Fi 連線、Hub 認證、能力宣告、`weave shot` 讀回 framebuffer、Molt OTA（v0.1.0→v0.1.1）與 mark_valid、回滾。
13. 周邊缺席路徑：拔掉／讀不到觸控 IC 或電量計時，能力不宣告且照常開機——只有原始碼與主機測試，沒有故意製造過。
14. 開機到可操作的時間、`display_present` 整頁與局刷的實際秒數。
15. **I2C 逾時是不是 OTA 寫 flash 造成的**（偏差 21 的成因是推論）：OTA 時 `weave device log` 對照 `ota: begin／chunk` 的時間，看電量計（0x55）與觸控（0x15）的 `ESP_ERR_TIMEOUT` 是否都落在 flash 擦寫的時段；有重試之後單次逾時應該不再出現 W，若仍有連續失敗（`consecutive 10`）就是真的匯流排問題。
