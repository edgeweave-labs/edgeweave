# Seeed reTerminal E1002（V1.2）實測資料

腳位只在 [`boards/seeed-reterminal-e1002.toml`](../../../../boards/seeed-reterminal-e1002.toml)（每筆有出處），這裡放上電方式、按鍵行為、已知的坑。
面板序列與查證過程見 `firmware/idf/e1002/components/e1002_board/SOURCE.md`。**2026-11-23 寫的時候韌體還沒在真機上跑過**：下面「已知」是從原理圖和官方資料讀來的，「待實機」是還沒驗的，真機後補。

## 識別（只讀，2026-11-23 已做）

- esptool 唯讀：ESP32-S3 (QFN56) rev v0.2、內建 PSRAM 8MB、flash 32MB（製造商 0xef、device 0x4019）、MAC `02:00:5e:00:01:09`。
- USB 轉序列是 **CH340**（`1a86:7523`，`/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`）：by-id 名稱沒有 MAC，`weave device` 靠 BOARDS 的 `usb_by_id` 認它，再用 chip_id 的 MAC 前綴 `68:9d:d2` 確認身分。
- 整顆 flash 已備份後才能寫入（`weave-device` 鐵則 3）。

## 上電與 USB

- 已知：USB-C → CH340 → UART0（GPIO43／44）。DTR／RTS 經兩顆 BC817 接 EN 與 GPIO0，所以 esptool 任何時候都能自動進下載模式，**不用按鍵、深睡中也可以**。
- 已知：晶片原生 USB 的腳（GPIO19／20）被當 I2C0，沒有 USB Serial/JTAG。console 是 UART0，開序列埠時 DTR／RTS 會重開機（照 `board-bringup`「讀序列埠」用 `dtr=False, rts=False`）。
- 已知：板上有 RST 與 BOOT 兩顆小按鍵（原理圖第 5 頁 K5、K4）；第 4 頁另有一顆滑動開關 SW1（功能待確認，可能是電源或模式開關）；開機前按住 BOOT＝ROM 下載模式。
- 待實機：只插 USB 不接電池時面板有沒有電（3.49 的教訓：先確認上電再判斷軟體）。這塊板子的面板沒有獨立電源腳，3.3 V 來自 SYS_3V3，預期插 USB 就有電。

## 面板

- 已知：整頁刷新約 15–20 秒，期間 BUSY 為低。韌體每次刷新印 `epd refresh mode=full|partial rect=x,y,w,h n=… busy_ms=… drf_ms=…`，`drf_ms` 約 15000–20000 才算面板真的在刷新；幾十毫秒＝BUSY 極性或面板有問題。
- 已知：冷開機（上電、按 RST、燒完重開）先畫六條純色直條，由左到右：黑、白、黃、紅、藍、綠；**要看約 20 秒**，之後正常畫面會再刷新一次（再約 20 秒）。看到全白或全黑不代表「驅動成功」，先看 log 的 `drf_ms`。
- 待實機：直條的實際顏色是否和面板色索引一致（索引 4 是保留、不能用）；畫面上下左右是否和人看到的一致（要用有文字的畫面確認，直條看不出上下顛倒）。
- **局部和整頁交替（2026-11-23 owner 決定，取代同日稍早的「局部刷新關閉」）**：局部刷新（指令 `0x83` 只驅動一個視窗）造成畫面**漸層偏藍**（owner 真機目視）。`boards/seeed-reterminal-e1002.toml`：`partial_max = 1`（連續最多一次局部，第二次變動一定整頁，`why=cap`）、`partial_clean = true`（通用板子選項：上一次是局部，下一次醒來就算內容沒變也整頁洗一次，`why=clean`，之後沒變才跳過）。
  節點每 30 分鐘醒來一次：這次局部、下次整頁，偏藍最多停留一輪。Hub 夜間洗白對 `partial_max>0` 的螢幕做，這塊回到名單裡（`partial_max=0` 那段時間不在）。要完全退回整頁：`partial_max` 改 0。
  **只在模擬與主機測試驗過（v0.1.3 之前沒上機）**，真機要看：(a) 局部那一輪 log 是 `epd plan mode=partial why=partial … n=1`，下一輪不管有沒有變都是整頁（`why=clean` 或 `why=cap`，`n=0`）；(b) 偏藍是否真的只留一輪、整頁後有沒有洗回白色；(c) 30 分鐘醒來洗白多出來的整頁（約 20 秒）對電池的影響；(d) 洗白之後再沒變是 `epd skip unchanged`。
- （以下是局部刷新第一次上機前的待驗清單，其中第 3、4 點已被上一條的交替方案取代）待實機（局部刷新，2026-11-23，**只在模擬與主機測試驗過，真機沒驗**）：節點核心現在會「沒變就不刷新」，改變範圍小時只驅動那一塊（指令 `0x83`，出處 GxEPD2，Seeed 官方函式庫沒有；細節與沒查到的事見 `firmware/idf/e1002/components/e1002_board/SOURCE.md`「局部刷新」）。
  真機上請依序確認：(1) 同一張畫面連送兩次，log 有 `epd skip unchanged`、面板沒閃；(2) 小改動時 log 是 `epd refresh mode=partial rect=…`，`drf_ms` 也約 15000（Spectra 6 沒有快速波形，不會更快），視窗外沒有被動到、視窗邊緣沒有殘影或錯位（`0x83` 的 y 終點 `+1`、x 對齊 8 像素是不是對）；
  (3) 連續做 4 次局部之後看白色有沒有偏藍，第 5 次（`why=cap`）整頁會不會洗回來；(4) 夜間洗白（Hub 03:00–05:00 送 `refresh=full`）有沒有發生。不對就把 `partial_max` 改成 0（板子 toml）即可退回整頁（2026-11-23 先這樣做過，後來改成交替，見上）。
- 待實機：ghosting 與刷新後的穩定度；是否需要在長時間不更新之後做一次清畫面。

## 按鍵

- 已知：KEY0／KEY1／KEY2＝GPIO 3／4／5，上拉、按下為低，有 100nF 硬體去彈跳。韌體再去彈跳 30 ms，按住 800 ms 發 long。
- 待實機：**左右到底是哪一顆**。[Zephyr] 寫 3＝Refresh（綠）、4＝Left、5＝Right；[Seeed wiki] 的註解寫 4＝右（白）、5＝左（白）。確認方法：請 owner 按一顆、用 `weave device log` 或 Hub 的事件看是 key1 還是 key2，記在這裡，再取名字。在那之前一律用 key0／key1／key2。
- 待實機：按鍵把深睡中的板子叫醒（ext1，低電位）的行為；叫醒後的 down／up／click 是核心補發的（因為板子醒來時按鍵多半已經放開）。

## 其他

- LED 綠燈 GPIO6 低電位才亮；蜂鳴器 GPIO45 高電位＝響（被動蜂鳴器，共振約 2.7 kHz，其他頻率會比較小聲）。
- 電池電壓量測：`VBAT_EN`（GPIO21）拉高才有電壓；百分比曲線沒有校準過，先看 `sense.battery` 的 voltage（mV）。
- SHT40 靠近電池與電路板，讀數可能偏高；沒和參考溫度計比過。
- **沒有有線待命**：USB 接著時也一樣走深睡循環（晶片看不出 USB 主機在不在）。要讀 log 用 `weave device log <節點> --wait 秒`。

## 真機紀錄
- 2026-11-23 首次燒錄（4a8bd49）：owner 目視開機測試圖，左到右「黑白黃紅藍綠」，與色索引對照（0 黑、1 白、2 黃、3 紅、5 藍、6 綠）及 4 bit 打包方向一致；初始化序列（Seeed_GFX）被面板接受。對照組：燒錄前出廠韌體畫面正常（owner 確認）。
- 同日：Wi-Fi 連上正式 Hub（RSSI -43），以 e1002-1 登記 13 項能力，之後照深睡循環睡下。
- 同日按鍵喚醒（owner 按左白鍵）：woke reason=button、key2 down/up/click → 左白鍵＝KEY2＝GPIO5、右白鍵＝KEY1＝GPIO4（Seeed wiki 對、Zephyr dts 的 Left/Right 反了）；SHT40 25.4°C／58.2%、電池 4116 mV（90%）合理。
- 同日相框上線：192,000 bytes 整張 image 經 Wi-Fi 1.7 秒送達、snapshot（384,000 bytes）讀回成功；owner 目視整張照片正確顯示 → BUSY 極性（高＝閒，照 Seeed_GFX）正確。HA 收到 sensor.edgeweave_e1002_1_*。
- 待量：drf_ms 實際秒數、深睡電流與電池續航。
- 2026-11-23 04:08 OTA 打通（相容層 ew_compat／Molt）：USB 燒 v0.1.0（factory）→ `weave device ota publish --board e1002`（v0.1.1）→ 醒來後 Wi-Fi 下載 855,296 bytes 約 14 秒 → 重開 → 回報 v0.1.1、槽 ota_0、pending 否、rejected 否。遠端 `weave device fw`／`device log` 皆可用。
- **版號規則**：Hub 只在「兩邊都是正式版號且公告版較新」才推（hub/molt_release.should_update）；`git-xxxx` 開發版號永遠不推。之後一律 `weave device build e1002 --fw-version vX.Y.Z` 再 `ota publish --board e1002`。
- 局部刷新（0x83）隨 v0.1.0 起上機；owner 目視偏藍，v0.1.2 起曾關閉（`partial_max=0`），2026-11-23 決定改成局部和整頁交替（`partial_max=1`＋`partial_clean`，分支 feat/e1002-partial-alternate，**尚未上機**）。
- 2026-11-23 10:43（真機、Hub trace）換頁等將近一分鐘：按鍵 → Hub 1 秒內送新頁 `show`、節點回 ok → 接著 `sleep.hold 40`；節點只有收尾（睡前）才刷面板，hold 把收尾延後 40 秒，所以「最後一次按鍵 → 40 秒 → 才開始 20 秒的刷新」。
  修正（分支 fix/e1002-page-latency，**尚未上機**）：hold 生效中收到 show 就提早上屏（`node_core.c` 的 `early_present_due`，等請求停 800 毫秒），刷新期間板子層持續取樣按鍵、事件排隊刷完補送，Hub 對這種會睡的慢面板的 RPC 逾時提高到 45 秒。規則見 `docs/sleep-cycle.md`「hold 中提早上屏」。
  待真機驗：(1) 按鍵到開始刷新是否約 1 秒；(2) 刷新（Wi-Fi 開著、電池）有沒有電壓下陷或重開機；(3) 刷新期間連按幾下，刷完後 Hub 是否照順序翻頁、最後一頁留在面板；(4) 刷新 20 秒期間 Hub 連線不斷、hold 的回覆沒有逾時；(5) 實際 `drf_ms`。
