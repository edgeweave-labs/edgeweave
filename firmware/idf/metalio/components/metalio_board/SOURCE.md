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
| 18 | 這一波不做的周邊 | PCF8563（開機把 RTC 時間套到系統）、SC7A20H、藍牙音訊 UART2（預設模式 1）、microSD 掛載與 USB 隨身碟、4G NT26、麥克風／喇叭／PA 政策、UVC 鏡頭、`PowerPolicy`（閒置待機、浅睡、LP 關機、欠壓鎖定）、Wi-Fi 配網、雲端 | 都沒有。腳位保持開機預設；SD DAT3（GPIO46）仍設輸入＋上拉保持高；PA 與 PA_SWITCH 開機為低 | SPEC-METALIO 第一波只做開機、顯示、觸控、按鍵、電量、OTA。**第二波 T4 之後：PCF8563 已啟用（偏差 24），`PowerPolicy` 的閒置待機與 light sleep 改成 EdgeWeave 自己的政策（偏差 22、31），電源鍵關機見偏差 25；其餘仍然沒有** |
| 19 | console 與電源管理設定 | `CONFIG_ESP_CONSOLE_NONE`＋次要 USB-Serial/JTAG；`CONFIG_PM_ENABLE`、浅睡、CPU 動態調頻 | console 走 USB-Serial/JTAG（主要）；沒有 PM、不浅睡、CPU 固定 240 MHz | log 要能經 USB 讀；**第二波 T4 之後：light sleep 已做（偏差 22、29），仍然沒有 PM、不調頻**；深睡是 T10 |
| 20 | 分區表 | `ota_0`／`ota_1` 各 5 MB（0x80000、0x580000）、`otadata` 在 0xd000，另有 `model`、`resources`、`font_data` | 計畫的新表：`factory` 3 MB（0x20000）、`ota_0／ota_1` 各 3.5 MB、`fbstore`、`sys`（FAT，這一波不掛載）、`coredump`；`otadata` 在 0x10000 | 有 factory 救援槽與 Molt OTA；原廠整份 flash 已備份（`factory-flash-16MB.bin`），可整份還原 |
| 21 | I2C 單次逾時（電量計） | `bq27220_gauge.cc`：讀暫存器逾時 50 ms（`kI2cTimeoutMs`），失敗就當這一次沒讀到、不重試；連續失敗每 10 次記一次 W（`++consecutive_err_ % 10 == 1`）。原廠沒有處理「flash 寫入期間」這件事（沒有 OTA 寫入同時讀電量的路徑） | 逾時（ESP_ERR_TIMEOUT）重試**一次**（`ml_i2c_should_retry`，上限 `ML_I2C_RETRY_MAX＝1`）才算一次失敗；規則只放在 `board_i2c.cpp` 的 `i2c_tx`／`i2c_txrx`（一件事一個主人），電量計、觸控、TCA9555、充電 IC、RTC 全部一樣，每次嘗試各自進出 I2C 閘門；NACK 與其他錯誤不重試；重試成功不記 W、不累計匯流排恢復計數；逾時值維持 50 ms（和原廠同值，TCA9555 等其他晶片維持 100 ms）。整次讀取最多 100 ms，在電量計鎖之內 | 真機資料（v0.2.0，2026-11-24）：OTA 開始寫入後約 2 秒出現 `BQ27220 read reg 0x0c failed: ESP_ERR_TIMEOUT (consecutive 1)`，下一次讀就好。flash 擦寫時 cache 關閉，I2C 驅動的等待來不及醒來，逾時是這個時段的預期現象，不是晶片或匯流排壞了（**這個成因是推論，沒有在真機量到，見「還沒在真機驗過」15**）。不拉長逾時：電量計鎖同時被充電維護任務與主迴圈用，逾時拉長只會讓它們一起等，而且 4 KB 擦除（約 45 ms）到 64 KB 區塊擦除（約數百 ms）怎麼拉都蓋不完；單次逾時算失敗又會把連續失敗計數推向 5 次的匯流排重設（對一條其實健康的匯流排做 `i2c_master_bus_reset`，風險比一次漏讀大） |
| 22 | light sleep 的喚醒來源與進出順序 | `power_hw_light_sleep_once`（power_hw.cc:402-456）：喚醒源只有 GPIO3（電源鍵，低電位）＋計時器（60 秒一片）；BOOT 明確關掉（短按不得叫醒）；睡前讓觸控晶片睡（`0xA5＝0x03`）、停 Wi-Fi、EPD_RST `gpio_hold_en`、`cx25601n_vreg_suspend_for_sleep`、等 UART 送完；醒來先鎖存電源鍵電位再 `gpio_hold_dis`、恢復充電任務 | 喚醒源是 **GPIO3（電源）、GPIO1（觸控 INT）、GPIO2（TCA9555 INT：音量鍵）、GPIO0（側鍵）**，全部低電位，加計時器（政策給，預設 600 秒）。**觸控晶片不睡**（它是喚醒來源）；MAIN_PWR 不關。睡前多做：拿面板鎖、拿 I2C 閘門（偏差 26）、先讀一次 TCA9555 輸入放開 INT；現在已經是低電位的 INT 腳這一次不當喚醒源（`ml_ls_plan`，記 log），電源鍵或側鍵正按著就不睡；醒來後多做：`gpio_wakeup_disable`、再讀 TCA9555、觸控 INT 改回下降沿中斷、把叫醒的那一下吃掉（偏差 27） | SPEC §4.2 要求「觸控、POWER、音量鍵可喚醒，喚醒後 app 狀態還在」，原廠只用電源鍵。卡在低電位的 INT（TCA9555 的 P1.4 ACCEL_INT 沒初始化、觸控 INT 的真實行為未知）會讓機器一睡就醒、空轉耗電，所以現有低電位的腳這一次不開。**MAIN_PWR 不關**：原廠待機會關（`QueueMainRailForModeLocked`），但它的持續時間是 30 分鐘內要關機；我們要在 3 分鐘到 30 分鐘的待機裡保留觸控叫醒，而觸控晶片是否在這條電源上未知（見「還沒在真機驗過」16），不關最安全，代價是待機電流較高 |
| 23 | 觸控讀取方式 | `lv_adapter_display.cc:194,458-468`：`TouchFeedTask` 每 10 ms 無條件輪詢（沒有註冊 INT 回呼；啟動 log 雖然寫 `IRQ`，原始碼沒有 INT 中斷）；待機時整個停掉 touch feed、晶片寫睡眠 | GPIO1 下降沿中斷（`GPIO_INTR_NEGEDGE`＋`gpio_isr_handler_add`）→ `vTaskNotifyGiveFromISR` 叫醒觸控 task → 讀暫存器 `0x02` 的 5 byte；手指還在（點數 > 0）每 10 ms 讀一次（和原廠同週期）直到放開（含 30 ms 放開去彈跳），再回去等中斷。等中斷最多 1 秒，逾時保險讀一次（INT 漏掉也不會永遠沒反應）。被觸控叫醒的那一下接觸在放開之前不送給 app（最多 3 秒） | 要觸控能叫醒 light sleep、並且閒置時不用每 10 ms 打斷 CPU 與 I2C（owner 要省電）。INT 的真實行為（點下去是一次脈衝還是持續低電位、自動睡眠時會不會拉）原廠沒有任何 INT 相關暫存器設定，只能真機量（見「還沒在真機驗過」17）；因此保留 1 秒的保險讀，真機確認後可以拿掉 |
| 24 | 時鐘：RTC 與 SNTP | PCF8563：`MetalioPeriph_InitPcf8563` 開機把 RTC 套到系統時間（即使 VL 位元為 1 也套用，只記 W）；時間主要由雲端 OTA 回應的 `server_time` 加時區偏移後設定，再「系統→RTC→再讀回系統」；沒有 SNTP | 開機用 RTC 設系統時間，**但 VL＝1 時不套用**（來源記 `none`，等 SNTP）；RTC 存本地時間（和原廠一樣：`localtime_r` 寫、`mktime` 讀），系統時間是真正的 UTC（TZ 固定 `CST-8`＝UTC+8）；連上 Wi-Fi 後 SNTP（`time.google.com`、`pool.ntp.org` 擇一可用）對上時把本地時間寫回 RTC；`sys.clock.now` 的 source 是 `rtc`／`sntp`／`none`；年份限 2000–2099（RTC 本身的限制）；解碼檢查 BCD 與範圍，不合法的內容當讀不到 | 這台沒有原廠雲端，時間要自己從網路來；VL＝1 表示晶片曾斷電、內容不可信，顯示一個錯的時間比沒有時間更糟。原廠的「伺服器時間加偏移塞進系統時間」讓系統 epoch 不是真的 UTC，app 的日期計算會錯，所以改成真 UTC＋TZ，RTC 內容（本地時間）仍和原廠相同。RTC 斷電後是否保持（有沒有備援電池）、SNTP 在家裡網路是否通要真機看（「還沒在真機驗過」18） |
| 25 | 關機序列 | `BeginPowerOffLocked`（power_policy.cc:548-560）：觸控先睡 → `PrepareForPowerOff`（power_hw.cc:342-359）：PA 關、MAIN_PWR 與 SCREEN_SOCKET_PWR 保持高 → `ShowPoweredOffScreen`（全刷 0xC7 後凍結刷新）→ `PwrOffTask`（power_hw.cc:361-385）PWR_KEY_PULSE 高 100 ms／低 100 ms **無限迴圈**直到斷電；刷圖後的 10 秒等待與腳位 park 在原廠是註解掉的 | 順序照原廠：`power_off_prepare()`（觸控睡 → PA 關 → MAIN_PWR、SCREEN_SOCKET_PWR 高）→ 呼叫者畫關機畫面並 `display_freeze()` → `power_off_now()`（脈衝高 100 ms／低 100 ms，脈衝半週期與原廠同值）。**脈衝反覆 10 秒還活著就停止**（USB 供電切不掉）：PWR_KEY 回到空閒高，`gpio_deep_sleep_hold_en`＋EPD_RST 鎖高，只留 GPIO3 低電位（ext1，RTC 上拉）喚醒進深睡；醒來＝重開機。整個序列永遠不把 TCA9555 P0.0（USB_MUX_SEL）寫低 | 計畫的敘述順序是「PA 關 → 軌 → 觸控睡」，但原廠原始碼是觸控先睡（`BeginPowerOffLocked`「关机第一件事」），這裡照原始碼。USB 供電時原廠的無限迴圈會讓機器看起來關了其實一直在跑（檢查重點 7）。深睡腳位狀態與 ext1 喚醒沒有原廠對照（原廠沒有深睡），見「還沒在真機驗過」19；USB_MUX_SEL 在深睡期間由 TCA9555 自己保持，ESP32 不碰 |
| 26 | I2C 閘門 | 無（原廠 light sleep 前只 suspend 充電任務，其他 I2C 使用者（電量計、TCA9555 輪詢）可能正好做到一半） | 執行期的 I2C 交易（TCA9555、電量計、觸控、充電 IC、RTC）一律經 `i2c_tx`／`i2c_txrx`／`i2c_probe_gated`，在整條匯流排的互斥鎖（閘門）之內；light sleep 前 `i2c_quiesce` 拿住閘門，保證沒有交易做到一半。等閘門的上限是該筆交易的逾時＋100 ms，拿不到就不睡。開機時的 probe 與讀 ID 不經閘門（那時還不可能睡） | 輸入任務每 10 ms 讀一次 TCA9555（約 1% 的時間在交易中）：睡眠把 I2C 週邊停在半途，從機可能拉住 SDA，要靠匯流排恢復救；「接一次就不用再改」不能靠機率 |
| 27 | 電源鍵與「叫醒的那一下」 | iot_button 給 click／long（3000 ms）／press down／up；開機時按著：`suppress` 到放開、放開後 `swallow_click` 吞掉那一下 click；待機中電源鍵由 `power_policy_standby_lp.cc` 自己量按多久：短＝dismiss、長＝關機；OTA 或欠壓時電源鍵被擋 | 同一個去彈跳（30 ms）狀態機但長按 3000 ms，按住到達就發 long、不等放開（`ml_pwrkey_*`）；開機按著照原廠忽略到放開（放開那一下的 click 也吞）；被電源鍵叫醒時，那次按壓的 click 吞掉（不會在叫醒後又被當成「進待機」）、long 照常（待機中按住 3 秒照樣關機）；醒來時還按著的音量鍵與側鍵、還壓著的手指，放開之前都不送給 node_core（最多 3 秒）；OTA 進行中電源鍵長按被擋（和原廠同）；電源鍵事件走另一條佇列（`sys_key_poll`），永遠不會進 node_core 的 `poll_key`；GPIO3 內部上拉（iot_button 預設 `disable_pull＝false`）、只讀不驅動 | 原廠待機中的處理是它自己的 UI 規則；我們的規則是「叫醒的那一下只是叫醒」，才不會一碰就醒又一碰就進待機（檢查重點 6）。左鍵與電源鍵永遠屬於系統（SPEC §11-4） |
| 28 | 面板：鎖、凍結、待機時不刷新 | 待機進入時先把待機畫面全刷（0xC7）再凍結刷新（`ParkEpdForStandby`），不下面板深睡指令（0x10）；關機畫面後 `freeze_updates＝true` | `display_present` 在遞迴互斥鎖內（刷新中別的 task 等，最多 30 秒）；light sleep 與關機畫面期間整段拿著鎖；`display_freeze()` 之後所有 `display_present` 回 -1、不碰面板。**這一版待機不刷新面板**（畫面保留最後一頁；待機頁是 T8），同樣不下深睡指令 | 原廠的 LVGL 自己序列化刷新；我們有兩個 task 會用面板（節點主迴圈、電源迴圈），沒有鎖會在刷新中途被打斷。關機畫面之後 Hub 推來新畫面會蓋掉它，所以要凍結 |
| 29 | light sleep 不開 PM | `power_hw_light_sleep_once` 整段包在 `#if CONFIG_PM_ENABLE`；沒有 PM 就直接回 `ESP_ERR_NOT_SUPPORTED`（原廠 sdkconfig 開 PM、浅睡、CPU 動態調頻） | 不開 `CONFIG_PM_ENABLE`、不做自動 light sleep、CPU 固定 240 MHz，直接呼叫 `esp_light_sleep_start()`（它不依賴 PM；PM 是自動進睡與調頻用的） | SOURCE.md 偏差 19 的取捨不變（沒有 PM、不調頻）；我們的待機是政策顯式進出，不需要自動。真機要確認不開 PM 時 `esp_light_sleep_start` 的實際電流（「還沒在真機驗過」16） |
| 30 | Wi-Fi 在睡前停、醒來重連 | `power_hw_wifi_stop／start`：`WifiStation::PauseForLp／ResumeFromLp`（只 pause，不 stop／deinit／destroy netif） | 睡前請平台層把到 Hub 的連線 `shutdown`（核心因此在睡前結束這一輪）、等 500 ms，再 `esp_wifi_stop()`；醒來 `esp_wifi_start()`（app_main 的事件處理函式接手連線）並重設 `WIFI_PS_MIN_MODEM`；不 deinit、不動 netif。Hub 會看到節點下線又上線，boot 計數不變 | 原廠的 PauseForLp 內容在它的 managed component 裡看不到（只有呼叫端），這裡用 esp_wifi 公開 API 做同樣的事。睡前先關連線，醒來第一個等待就重連，不用等一條死連線逾時 |
| 31 | 待機與睡眠的時間 | 閒置 3 分鐘 → 待機（`kIdleToStandbySecDefault`）；待機中 light sleep 以 60 秒為一片（`kLightSleepSliceUs`）；待機累計 30 分鐘 → 關機（`kStandbyToShutdownSecDefault`） | 閒置 `METALIO_STANDBY_MIN`（預設 3）分鐘 → 待機；電池時待機後立刻進 light sleep，計時器每 **10 分鐘**醒一次（SPEC：待機頁時鐘每 10 分鐘更新一次），醒來後至少醒著 45 秒（Wi-Fi 重連、Hub 補推畫面或 OTA）再睡；**USB 接著不進 light sleep**（只換待機狀態）；OTA 進行中不進待機也不睡；電源鍵短按立刻進待機。待機 30 分鐘後的動作不是關機而是深睡（T10） | SPEC §4.2 與計畫的主控者決定；插著 USB 時 light sleep 會讓內建 USB-Serial/JTAG 斷線，省電也沒有意義 |
| 32 | 判斷「誰叫醒的」 | 電源鍵：醒來當下鎖存 GPIO3 電位（`s_gpio_wake_power_low`），已放開仍當 POWER 短按（只有一個喚醒源） | 有四個喚醒源，S3 沒有「哪個 GPIO 叫醒的」狀態暫存器（`esp_sleep_get_gpio_wakeup_status` 只有別的晶片有），所以用醒來當下哪些腳還是低電位來推；全放開了就記 `ML_WAKE_UNKNOWN`（仍當成人叫醒的：離開待機）。計時器叫醒＝0 | 原廠只有一個喚醒源所以不用判斷。短觸的 INT 脈衝或短按可能在讀之前就結束，推不出來也不影響行為（離開待機、吃掉那一下） |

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
16. **MAIN_PWR 供電給誰、待機電流**（偏差 22、29）：觸控、面板、TCA9555 是否在 MAIN_PWR（P0.6）這條電上；light sleep 的實際電流（用電量計讀數量一小時）與喚醒延遲；GPIO0（側鍵，strapping 腳）當喚醒來源是否穩定；不開 PM 時 `esp_light_sleep_start` 的電流。
17. **CST816S INT 的行為**（偏差 23）：點下去時 INT 是一次脈衝還是持續低電位、手指按住時的樣子、晶片自動睡眠時碰一下會不會拉 INT；用觸控叫醒 light sleep 是否可靠；日誌裡 `touch read failed` 是否出現。確認後可以拿掉 1 秒保險讀。
18. **RTC 與 SNTP**（偏差 24）：PCF8563 斷電後時間是否還在（有沒有備援電源、VL 位元）；SNTP 在家裡網路是否通；對時後拔網路重開機，`sys.clock` 是不是 `rtc` 而且時間對。
19. **關機與深睡**：電源鍵按住 3 秒是否真的由我們的程式處理（原廠說明寫「電源 IC 3 秒硬關機」，讓韌體不理電源鍵按住 15 秒看會不會斷電、幾秒斷，見計畫「上機要確認」2）；開機要按多久（計畫 1）；PWR_KEY_PULSE 100／100 ms 多久斷電、USB 接著時會不會斷（計畫 3）；USB 接著時 10 秒後進深睡、深睡時 ESP32 腳位（EPD_RST、USB_MUX_SEL 在 TCA9555 上不受影響）與電源鍵 ext1 喚醒是否正常。
20. **醒來後重連與計時**：light sleep 時 `esp_timer` 是否照樣前進（核心的重連計時靠它；若不前進，醒來要多等最多 30 秒才重連，45 秒的醒著時間仍然夠，但要記下實測的重連秒數）；醒來到 Hub 重新連上要幾秒；`weave device health` 的 boot 序號在睡醒前後必須不變。
21. **VBUS_STAT 讀值**：接 USB 電腦、接充電器、沒接三種情況的 REG 0x1E bits[2:0]（計畫「上機要確認」12）。
