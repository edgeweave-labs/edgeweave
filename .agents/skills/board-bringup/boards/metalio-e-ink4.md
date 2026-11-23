# Metalio E-Ink 4 實測資料

腳位只在 [`boards/metalio-e-ink4.toml`](../../../../boards/metalio-e-ink4.toml)（每筆有出處 [CZ]／[DEV]），這裡放上電方式、按鍵行為、備份與還原、已知的坑。
板子層沿用原廠驅動的對照與偏差見 `firmware/idf/metalio/components/metalio_board/SOURCE.md`。**2026-11-23 寫的時候韌體還沒在真機上跑過**：「已知」是從原廠原始碼和 owner 這台的原廠開機 log 讀來的，「待實機」是還沒驗的。

## 識別（只讀，2026-11-23 已做）

- esptool 唯讀：ESP32-S3 (QFN56) rev v0.2、PSRAM 8MB（octal）、flash 16MB、MAC 前綴 `10:20:ba`。
- USB 是晶片內建 USB-Serial/JTAG（`303a:1001`，`/dev/ttyACM0`），by-id 名稱帶 MAC，`weave device` 不需要名字提示（和 epd154g／lcd349 同）。
- 原廠是 v2.0.65（IDF v5.5.5），比公開 repo（v2.0.63，d12f481）新；行為以實機為準。

## 原廠備份與還原（對照組）

- 整份 16MB 原廠 flash 備份在 `~/Projects/maintainer/out/metalio-e-ink4/factory-flash-16MB.bin`（`verify_flash` 比對過，旁邊有 sha256）。**裡面有 owner 的 Wi-Fi 密碼，不進 repo、不外傳。**
- 還原：`write_flash 0 <備份檔>`（整份，從位址 0）。要燒我們的映像之前，備份先確認還在（`weave device flash metalio` 本來就要求有驗過的備份）。
- 原廠開機 log（對照組）：同資料夾 `factory-boot.log`（也含私人資訊，只讀）。我們的開機 log 要逐項對照：TCA9555 `out=0x0a73 in=0x1180`、BQ27220 online @0x55 電壓約 4362 mV（滿電）、SD 卡掛載、SSD1677 ready、CST816S ready。

## 上電與 USB

- 已知：側邊電源鍵**長按**開機（GPIO3 是 strapping 腳，系統保留，只讀不驅動）。
- 電源鍵（第二波 T4 起）：短按＝進待機（待機中短按＝叫醒）；**按住 3 秒由我們的韌體處理關機**（畫 POWER OFF → PWR_KEY_PULSE 100／100 ms，照原廠 power_hw.cc；USB 供電切不掉時 10 秒後改進深睡等電源鍵）。「電源 IC 3 秒硬關機」的說法和原廠程式不一致，真機確認前不要當事實（SOURCE.md「還沒在真機驗過」19）。開機當下按著的那一次忽略到放開為止。
- 待機與 light sleep（T4）：閒置 3 分鐘進待機；**電池時**再進 light sleep（電源鍵、觸控、音量鍵、側鍵叫醒，計時器每 10 分鐘醒一次；醒來不是重開機），**插 USB 不進 light sleep**。log 關鍵字：`standby enter`、`light sleep enter`、`light sleep exit … by=`。
- 時鐘（T4）：PCF8563（0x51）開機設系統時間，連網後 SNTP（`time.google.com`、`pool.ntp.org`）對時並寫回 RTC；時區固定 UTC+8；`sys.clock.now` 回 `rtc`／`sntp`／`none`。
- 已知：**關機狀態插 USB 會 `error -71` 列舉失敗**，開機後要重插線才認得到。
- **USB_MUX_SEL（TCA9555 P0.0）開機必須拉高**：FSUSB42UMX 高＝燒錄／除錯（內建 USB-Serial/JTAG）、低＝USB 鏡頭。沒拉高下次就燒不了錄。韌體在板子 init 的第一個 TCA9555 寫入就設高（有原始碼守衛測試）。
- 已知：啟用 SD 當 USB 隨身碟（MSC）時，燒錄口消失（互斥，GPIO19／20 共用）。我們的韌體不做 MSC。
- 待實機：燒錄時要先進 ROM 下載模式（BOOT 按住重開，或 esptool 透過 USB-Serial/JTAG 自動 reset）；`weave device` 的等待流程在這塊板上是否都順，真機才知道。

## 面板

- 已知：3.97 吋 GDEM0397T81、SSD1677、原生橫向 800×480；EdgeWeave 以直向 480×800 登記場景，板子層旋轉。BUSY 高＝忙。
- 已知：全刷用 fast LUT（0xC7）、局刷用局刷 LUT（0xCF）且每次都整頁寫進 RAM（原廠不開視窗）。
- 待實機：開機測試圖四個角各一個 L 形標記＋中間「EdgeWeave」，用來確認方向與不鏡像；局部刷新殘影、`partial_max`（初值 4）是否合適、`busy_ms` 的實際值。
- 顯示優化（T11）：原廠五種刷新模式已移植、局部只送改變的視窗、板子 toml 有 `partial_area_pct／partial_budget_pct／full_after_s／clean_fast`；上機量測用 `--sdk-opt CONFIG_EW_EPD_BENCH=y`，讀法與拍鬼影圖的步驟在 `docs/metalio-epd-bench.md`。

## 按鍵與觸控

- 已知：蓋板三顆虛擬鍵是觸控座標 Y=900（面板外），x=80／240／400。原廠 config.h：HOME＝80、NEXT＝240（註解「蓋板中」）、PREV＝400（註解「蓋板右」）。
- 待實機：**原廠的說明圖和 config.h 註解相反**（SPEC 記錄），中鍵與右鍵到底各是 NEXT 還是 PREV 要真機按一次確認；在那之前 `home`／`prev`／`next` 的對應照 config.h。
- 已知：音量鍵在 TCA9555（P0.7＝音量－、P1.0＝音量＋，低有效）；BOOT（GPIO0）當側鍵 `side`。POWER 不送給 node_core。
- 已知：觸控 CST816S I2C 400 kHz、中斷 GPIO1、RST 在 TCA9555 P1.1；原廠開機 log 顯示 `CST816S: IC id: 0`（讀到的 ID 是 0 也算正常，原廠就是這樣）。
- 待實機：觸控座標方向（直向、不鏡像）、四個角點選、虛擬鍵的長按。

## 電池

- 已知：BQ27220＋CX25601N 充電；原廠 SOC 是電壓線性估算（3.3 V＝0%、4.33 V＝100%），不讀晶片的 SOC 暫存器。實測滿電 4.36 V（原廠顯示 99%）。
- 已知：充電 IC 要照原廠初始化（關 D+/D- 自動識別、關看門狗、VREG 4400 mV、ITERM 60 mA、ICHG 預設 1000 mA）才會照原廠的方式充；電壓 ≤ 3100 mV 且無外電時原廠會讓電池斷路（BATFET shutdown，欠壓保護）。
- 待實機：電量曲線、充電電流、低壓行為。

## 其他

- 4G（NT26）內建一張大陸流量卡，在台灣註冊被拒；這一波不碰。原廠流量卡資訊（ICCID、IMSI、IMEI）不進 repo、不進 log。
- SD 卡座：DAT3（GPIO46）要保持高（內部上拉）。這一波不掛載 SD。

## 真機紀錄
（空：第一次上機後在這裡補）
