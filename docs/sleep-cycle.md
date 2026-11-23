# 會睡覺的節點：一次醒來怎麼運作

實作：`firmware/node_core/node_core.c`（`node_run_cycle`）、`sim/node.py`（`SimNode.cycle`，同一組規則）。
契約：`node.sleep`（`contract/capabilities.toml`）：數據點 `woke`、方法 `hint`／`status`／`hold`、`display.scene.show` 的 `next_wake_seconds`。
測試：`tests/test_wake.py`（Python 模擬節點）、`tests/test_node_fw.py`（C 節點，同一組情境）。

## 為什麼流程反過來

模擬版的 app 自己計時去問用量再畫。真機要省電，兩次更新之間深度睡眠、不在線，所以**由節點醒來驅動**：

1. 節點醒來（計時器、按鈕、首次開機）→ 連 Wi-Fi → 連 Hub → 認證（區網，見 `docs/auth.md`）→ 發能力宣告（新的 `boot_id`）→
   在 `node.sleep` 發布「醒了」`woke { reason, missed, failures, offline, reset?, boot? }`。
   `reset`（`ResetReason`：power_on／deep_sleep／panic／task_wdt／brownout…）是晶片這次**開機**的原因，`boot` 是第幾次開機（保存 log 的 RTC 記憶體斷電後歸 1）；
   同一次開機裡有線待命的 check-in 每輪都帶同一組值，`boot` 跳號代表兩輪之間重開機過。兩個都是選用欄位，舊韌體不帶。`weave device timeline <節點>` 用它們把一段時間的來去印成時間線。
2. 訂閱 `woke` 的 app 決定：送新畫面（`show` 帶 `next_wake_seconds`），或只回 `hint`（內容沒變，下次什麼時候再來）。
3. 節點收到其中一個、回覆（`show` 在畫面通過驗證之後立刻回 ok，刷新面板在回覆之後；Wi-Fi 先關）就睡。
4. 等了 `wait`（預設 20 秒）什麼都沒收到：照上次的間隔自己去睡，`missed` 加一，下次醒來在 `woke` 回報「沒人理我」。
5. 連不上 Wi-Fi 或 Hub（含認證失敗）：`failures` 加一，指數退避睡回去，畫面保留上一張；
   連續失敗達門檻（3 次）才在右上角畫一個離線標記（要刷新一次，所以只畫一次）；連上之後下一次 `show`（或沒有新畫面時的一次刷新）會把它擦掉。

Hub 沒有新增信箱。睡覺期間 app 來的 `show`／`hint` 不會被存起來：節點不在線，RPC 回 `offline`；app 只在收到 `woke` 之後才送。

## 數字（兩邊一樣）

| | 值 | 在哪 |
| --- | --- | --- |
| 等 app 的時間 `wait` | 20 秒 | `node_config.wait_ms`／`sim.node.WAKE_WAIT_SECONDS` |
| 沒人給過間隔時睡多久 | 900 秒 | `default_interval_s`／`DEFAULT_INTERVAL` |
| 退避 | 60 秒起、每次加倍、上限 3600 秒 | `backoff_base_s`／`backoff_max_s` |
| 離線標記門檻 | 連續 3 次 | `offline_after` |
| `next_wake_seconds` | 1 秒到 30 天 | 契約；超出整個呼叫被拒 |
| 睡眠下限（C 節點） | 30 秒 | `min_sleep_s`：睡的時間 = `next_wake_seconds` − 醒著用掉的秒數，不低於 min(它自己, 30) |
| `hold` 上限 | 600 秒 | `max_hold_s` |
| 收到答覆後再多等（C 節點） | 1 秒 | `linger_ms`：讓 `hold` 之類的指令來得及 |

| 有線待命的 check-in 上限 `standby_checkin_s` | 300 秒（0＝不跑） | `node_config.standby_checkin_s`（預設在 `node_config_defaults`，板子要改才在 `app_main` 設，不寫死板子） |

C 節點會扣掉醒著的時間；Python 模擬節點不會（它沒有真的醒著）。

## 持久的狀態（NVS）

`failures`、`missed`、`last_interval`、`offline`（`state`，12 bytes）。
面板內容（framebuffer）在 RAM 裡留不住：每次 `show` 之後壓成調色盤大小的 bpp 存起來（ESP-IDF：`fbstore` 分區，5 個輪流寫的槽；Linux：檔案），
醒來還原，所以 `snapshot` 讀回的永遠是面板上實際的畫面。
打包用的暫存區：打包後放得進 `NODE_RPC_MAX`（16 KB）的畫面用收訊緩衝；放不進的（E1002 的 800×480 是 192,000 bytes）用 framebuffer 後面多給的那一段，平台要照 `node_fb_needed(board)` 配 framebuffer（放 PSRAM）；
沒配的話存檔會被略過（核心印一行 `fb: no scratch space …`），醒來讀回的是空白。

## 驗收怎麼讀回畫面

節點睡覺期間不在線，讀不到畫面。驗收時：工具先連上 Hub、看著能力池，節點一出現（`boot_id` 變了）就呼叫 `node.sleep.hold`（最多 600 秒），
再 `display.scene.snapshot`。（tests/test_node_fw.py 的 `grab` 就是這樣做的。）
讀遠端 log 同一個做法：`weave device log <節點> --wait 秒`（`--follow` 期間持續 hold，結束時把 hold 改成 1 秒＝放開；契約沒有獨立的 release，`hold` 是覆蓋不是取最大值）。

## 安全模式

開機後 BOOT 一直按著超過 1.5 秒 → 不睡覺、不連網、不碰 flash，只在序列埠印字等著，隨時可以重新燒錄
（開機前就按住 BOOT 的話，ROM 直接進下載模式，應用程式不會跑）。

## 真機才能驗的（A 段沒有驗，也不能用主機上的結果代替）

- 深睡真的進得去、真的醒得來：GPIO17（VBAT 閂鎖）與 GPIO6 的 hold 順序（電子紙專案的 dev skill 記了三個前人踩過的坑）、
  ext1 按鈕喚醒、`wake_reason` 的對應、睡眠期間序列埠安靜。
- 四色面板整頁刷新要多久（產品專案量過：約 14–21 秒）、殘影（目前一律用完整波形）、深睡電流（沒有電表就不量）、Wi-Fi 連線時間。
- 長按 BOOT 進安全模式（按住 BOOT 喚醒時，ROM 會不會把它當成下載模式，要上機看）。
- USB Serial/JTAG 當 console（`CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG`）在這塊板子上是否如預期。
- 主任務堆疊（12 KB）夠不夠、NVS 與 `fbstore` 的實際讀寫。

## 有線待命的定時 check-in（node_core，2026-11-20）

USB 接著、進了有線待命，以前只有 tap、BOOT、新的 BLE link 或 USB `weave device wake` 才會再跑一輪，所以 Hub 公告的 OTA 和 app 要推的新畫面
要等有人碰板子才送得進去（真機：公告 v0.1.4 後等了 8 分鐘，節點都沒有出現）。現在待命時也有「下次醒來」，和電池深睡的定時醒來是**同一個概念、同一個數字**，不是第二套：

- 一輪結束時算出 `result.sleep_seconds`（app 的 `hint`／`next_wake_seconds`、沒人理就是上次的間隔、連線失敗就是指數退避）。深睡就睡這麼久；
  有線待命就等這麼久，但**最多等 `standby_checkin_s`（預設 300 秒＝5 分鐘）**，**不低於 `min_sleep_s`**（預設 30 秒）。
- 時間到：node_core 在待命迴圈裡自己再跑一輪（`wired_again`，醒來原因 `timer`）：連上 Hub、認證、宣告、發「醒了」，Hub 趁這時候推 OTA 和新畫面，做完回待命。
- 失敗：連不上就走原本的退避（60 秒起、每次加倍、上限 3600 秒），但待命時同樣被 `standby_checkin_s` 封頂，下限 `min_sleep_s`，所以最緊也是每 30 秒一次，不會緊密迴圈；
  成功一次就歸零（和深睡共用 `failures`）。
- 設定：`node_config.standby_checkin_s`。預設值在 `node_config_defaults`（300）；某塊板子要不同就在它的 `app_main` 設，0 關掉。主機版節點用 `--standby-checkin S`（另有 `--min-sleep`、`--backoff-base`、`--backoff-max`，測試縮短時間用）。
- 板子層只提供時間（`now_ms`）與待命（`wired_present`／`wired_wait`），排程判斷全在 node_core（`standby_due_s`），主機可測：`tests/test_standby_checkin.py`。
- USB 離開之後仍是原本的 5 分鐘寬限、再照 `sleep_seconds` 深睡；check-in 那一輪在寬限期間也會跑。

## 有線待命時的喚醒節流（lcd349，`firmware/idf/lcd349/main/ble_retry.h`）

待命中任何自動喚醒（觸控、BLE 重試、bridge 重連的新 link）都要隔過「上一輪結束後的最短間隔」：上一輪成功隔 300 ms；
失敗隔 1 秒起每次加倍，上限 30 秒（新 link 只受 300 ms 限制）。人下的指令（序列魔術字、按 BOOT）不受限。
觸控只有「按下」（down）叫醒，放開（up）、move、tap 不叫醒；按下／放開在 `touch_debounce.h` 去彈跳（沒接觸要連續 120 ms 才算放開，
兩次 tap 至少隔 250 ms）。同一條 BLE link 的第二輪起，開 session 前先清掉上一個 session 的殘餘 frame（丟到連續 120 ms 沒有新 frame）。
2026-11-19 真機：沒有這些，觸控抖動讓板子每 130 ms 重跑一輪、每輪 25 ms 內失敗，221 次／35 秒。

觸控喚醒只認「完整放開之後的新按下」（`firmware/idf/lcd349/main/touch_wake.h`，`tests/test_touch_wake.py`）：收到 up 之後還要安靜 1 秒沒有新的 down／up 才算放開。
手指壓著不放（沒有 up）或一直抖（down／up 之間不到 1 秒）時，一輪結束也不會再被叫醒；跑一輪的過程中輪詢到的觸控事件照樣記進同一個判斷。
叫醒這一輪的那次接觸怎麼處理看叫醒前螢幕亮不亮（Touch Bar v2「關屏後第一下只喚醒，不觸發按鍵」）：關著＝整段吃掉（`touch_stream.h` 的 `ew_ts_swallow`：不送 move、tap，up 照記進上面的判斷、不送給 app）；亮著＝這次接觸一定要交給 app，待命中讀到的 down、move、up、tap 先收進 `touch_replay.h`，一輪的連線好了由 `p_touch` 先依序補完再讀即時的（只收叫醒的那次接觸，抖動後續的成對 down／up 不補）。兩種都不會因為同一次接觸再開一輪。
每次接觸依序回報 down、0 或多個 move、up，位移小又短的另有 tap（規則與節流見 `touch_stream.h`，`tests/test_touch_stream.py`）。
2026-11-20 真機：owner 點了三下，板子之後每約 2 秒跑一整輪（boot_id 每輪都換）持續好幾分鐘；沒有重開機，是觸控喚醒不斷觸發。

OTA 收韌體時節點不輪詢觸控與按鈕（事件留在平台那邊，OTA 結束後才送）：每個事件是一則兩個 frame 的訊息，抖動時會拖慢主迴圈的收訊。

## 電池模式：螢幕亮著就不睡（lcd349，owner 裁示 R10，v0.1.9）

實作：`firmware/node_core/node_core.c`（`screen_hold_active`、螢幕待命）、`firmware/idf/lcd349/main/boot_wake.h`（醒來規則）、`app_main.cpp`（`p_sleep` 的喚醒源）。
測試：`tests/test_battery_mode.py`。`node_config.battery_mode`（板子打開，預設 0）；平台要給 `screen_is_on`。

真機現象（2026-11-21）：每一輪 2～3 秒就收尾、深睡 300 秒，螢幕幾乎都是暗的，碰了沒反應（深睡的喚醒源只有定時和 BOOT）；插著 USB 時 SOF 因主機自動 suspend 時有時無，
「有沒有 USB」決定睡不睡，行為跟著晃；每一輪的畫面要等收尾才上屏，離線的輪還把面板洗成白的。規則：

- **螢幕亮著＝這一輪不收尾、不深睡**，連線與 app 一直開著（觸控、畫面、RPC 照常流動，app 送的畫面**立刻**上屏，不等收尾）。**和供電來源無關**：USB 的 SOF 掉了也一樣。
  螢幕滅了（閒置到時，或 `display.backlight.off`）才收尾（答覆之後的 linger 從螢幕滅的那一刻起算），之後照常睡（有 USB 走有線待命，沒有就深睡）。
- 連線中途斷了、螢幕還亮：進**螢幕待命**（不深睡），觸控／BOOT／新的 BLE link 叫醒再跑一輪，定時 check-in 到了也自己再跑（失敗照退避）；螢幕滅了才睡。
- **閒置永不（0）只在靠電池時封頂 300 秒**（`NODE_BATTERY_IDLE_CAP_S`，純函式 `node_idle_effective_s`；韌體、主機版、Python 模擬節點同一條規則）。USB 上永不就是永不。
- **定時喚醒不亮螢幕**（沒有人在看；只留一則「滅」的 state 讓 app 知道螢幕是暗的）；**BOOT 喚醒**亮螢幕（why＝button，醒來原因 button）；
  **觸控喚醒**亮螢幕（why＝touch，醒來原因 other：觸控不是按鍵，不憑空發 BOOT 事件），馬上開一輪，叫醒的那次接觸整段吃掉（「關屏後第一下只喚醒」，app 收到 why＝touch 回 HOME）。
- 開機測試圖（R/G/B/W）只在晶片剛上電（reset＝power_on）時跑；OTA 重開、當機重開、深睡、觸控喚醒都不跑（不延遲 3 秒、不閃色）。
- `esp_sleep_get_wakeup_cause()` 在軟重開之後還留著上一次深睡的原因，只有重開原因是深睡喚醒時才採信。
- 沒有存檔的板子（lcd349 的 `fb` 不存）：同一次開機的下一輪沿用 RAM 裡的 framebuffer（`fb_live`），不再每輪歸零（`weave shot` 讀回全白、離線標記把畫面洗白的原因）；
  還沒畫過時的空白色，自己發光的螢幕（`spec.emissive`）是 black（開機清成黑），反射式是 palette[0]。離線標記畫完用「先存底下 100 個像素再還回去」，不再從存檔還原整張。

### 觸控喚醒（深睡中）
觸控 INT → TCA9554 EXIO0 → TCA9554 的 INT 輸出 → **GPIO8**（V2 的 EXIO_INT，低電位有效、開汲極）。睡前 `exio_int_clear`：最多讀 5 次輸入暫存器（INT 要讀過才放開）、確認 GPIO8 回高，才把 GPIO8 加進 ext1（和 BOOT 同一組 ANY_LOW，RTC 上拉）；
放不開（INT 一直低）就只留 BOOT 和定時，免得一睡下去就被叫醒（開關機循環）。TCA9554 的 INT 對所有輸入腳都會動（IMU、RTC 的中斷腳），所以連續 5 次「觸控喚醒卻整段沒有讀到觸控」就當雜訊，下一次睡不設觸控喚醒源，之後一次定時或 BOOT 喚醒就恢復。
**沒在真機驗證**：假設是觸控晶片（AXS15231B）只送 DISPOFF、不進睡眠，深睡期間 INT 照常動。碰了沒醒的話退路就是只靠 BOOT（把 `ew_exio_arm` 的結果固定成 0）。

### 診斷：reset／boot
`woke.reset`／`woke.boot` 是這次**開機**的值（`esp_reset_reason()`＋Molt 的 RTC 計數）；有線待命的 check-in 輪每輪帶同一組值（同一次開機）。
2026-11-21 Hub trace 裡「reason timer、reset software、boot 1 每一輪都一樣」就是這樣：板子在 USB 有線待命，從 OTA 重開機（software）之後一直是同一次開機，沒有深睡過；
真的深睡醒來時 IDF 的 reset 是 `deep_sleep`，boot 加一（主機版 `--sim-boot` 照這個規則驗 node_core 的回報）。真機上要驗：拔掉 USB 睡一輪，`weave device timeline` 的 reset 應該是 deep_sleep、boot 跳號。

## 電子紙：沒變就不刷新、局部刷新（2026-11-23）

一輪結束（有人答覆了 `show`）時，核心不是直接刷新面板，而是先決定「要不要動、怎麼動」（`firmware/node_core/node_refresh.c`，模擬節點 `sim/node.py` 經 `build/libnode_refresh.so` 用同一份）：

1. 拿新畫面和**存檔裡的舊畫面**（`fbstore`，醒來時還原的那一份）逐像素比，算出差異的外框。
2. 規則（第一條成立就停；E1002 自 2026-11-23 起 `partial_max＝1`、`partial_clean＝true`＝局部和整頁交替，見下）：`refresh=full`→整頁（歸零，畫面沒變也刷）；沒有可信的舊畫面（沒存過、讀不回來、上次刷新失敗）→整頁；**完全沒變→跳過：不刷新、也不重寫存檔**（log 印 `epd skip unchanged`；例外：板子宣告 `partial_clean` 且上一次刷新是局部，見第 8 點）；
   板子沒宣告 `partial_max`→整頁；`refresh=partial`→局部（不看上限與面積，實驗用）；改變外框的面積超過整頁一半→整頁（歸零）；連續局部次數已到 `partial_max`→整頁（歸零）；其他→局部（次數加一）。
3. 連續局部次數放在 NVS 的 `state`（第 11 個 byte），不放 RTC：深睡、重開機、斷電（面板內容還在）都接著數，不會因為斷電歸零而多做幾次局部。
   第 12 個 byte 是「面板上是什麼不確定」（上次刷新失敗、或畫了離線標記但存檔沒跟上）：下一次一定整頁，並且不拿存檔當舊畫面。
4. 發光螢幕（`spec.emissive`，LCD／OLED）不比對，行為完全照舊；沒有存檔的板子（比不了）一律整頁。
5. 離線標記（右上角 10×10）：畫面沒變，所以支援局部刷新的板子只驅動那一小塊；連上之後下一輪把標記擦掉時，這一塊會併進差異外框。
6. 夜間洗白不在節點：Hub 在每天 03:00–05:00（預設）對宣告了 `partial_max` 的螢幕送一次 `refresh=full`（`hub/nightwash.py`），所以節點只需要認 `refresh` 參數。

7. **hold 中提早上屏（2026-11-23）**：會睡的螢幕收到 `show`，若這一輪確定還會繼續醒著（`node.sleep.hold` 生效中、不在 OTA）就不等收尾，立刻照上面同一套規則刷（`node_core.c` 的 `early_present_due`）。
   真機現象：Hub 換頁時（按鍵）一送完新頁的 `show` 就送 `hold 40`，收尾被延後 40 秒，電子紙的整頁刷新（約 20 秒）要等到那之後才開始，按鍵到換頁將近一分鐘。
   - 條件不認得任何板子：有新畫面沒上屏、hold 生效中、不是 OTA、最近 `present_settle_ms`（預設 800 毫秒）沒有新的請求進來。沒有 hold 的一般醒來照舊在收尾時刷（show 回覆之後 linger 就收尾，不會多等也不會多刷）。
   - 為什麼要等請求停一下（settle）：刷新會阻塞主迴圈約 20 秒，期間節點不讀連線、不回任何請求。Hub 換頁時 `show` 回覆之後幾毫秒內就送 `hold`；連按幾下鍵，Hub 也會連續送幾張 `show`。
     等請求停下來才刷，`hold` 才不會卡在刷新後面，連續的 `show` 也合併成最後一張（刷新中到的 `show` 留在接收緩衝，刷完處理、再等 settle，所以一串 `show` 只刷最後一張，不排隊刷好幾次）。
   - 刷新期間的按鍵：板子層在等 BUSY 的時候繼續取樣（`ed2208_set_idle_hook` → `board::keys_sample`），事件排進佇列，刷完核心照順序補送，Hub 照順序翻頁、最後一頁留在面板上。
   - Hub 端：節點在刷新時不回請求，所以 Hub 對「宣告了 `refresh="slow"` 又 `sleepy`」的節點，每個請求的逾時都不低於 `SLOW_PANEL_RPC_TIMEOUT`（45 秒，`hub/hub.py`）；`hub-deploy` 自己的等待時間再多 2 秒。BorrowLink 本身沒有 keepalive 或閒置逾時（只有連線建立時的握手逾時），不會因為阻塞 20 秒斷線。
   - 刷新期間 Wi-Fi 是開著的（收尾時刷的話，核心先關線、`p_net_close` 會關 Wi-Fi）：電池模式下刷新電流加上 Wi-Fi 的尖峰會不會造成電壓下陷，**沒在真機驗**。

8. **局部和整頁交替（2026-11-23 owner，E1002）**：局部刷新（指令 `0x83` 只驅動一個視窗）會讓畫面漸層偏藍。E1002 的 `partial_max＝1`：連續最多一次局部，下一次變動一定整頁（`why=cap`）。
   通用的板子選項 `partial_clean`（契約 `display.scene.spec.partial_clean`，`boards/*.toml` → `firmware/tools/gen_board.py` → `node_board.partial_clean` → `node_refresh_decide`；模擬節點讀同一個 spec 欄位）：
   上一次刷新是局部（`partial_n > 0`），這次醒來就算內容沒變（或這一輪 app 只回 hint、沒有 show）也整頁刷一次（`why=clean`，log 印 `epd plan mode=full why=clean …`），連續局部次數歸零；洗完再沒變就照常跳過。
   節點每 30 分鐘醒來一次時：這次局部、下次整頁（內容變動或洗白），偏藍最多停留一輪。沒宣告 `partial_clean` 的板子行為完全不變。
   - 洗白只在「下一次醒來」做：同一輪裡已經刷過面板（hold 中提早上屏的局部）時不會馬上又整頁；沒人答覆的一輪（連不上、逾時）不動面板，局部次數留著。
   - 離線標記本身是局部，不在那一刻洗白（洗白留給下一次有答覆的醒來）。
   - 夜間洗白（第 6 點）：E1002 現在 `partial_max>0`，回到 Hub 的洗白名單裡。

每一輪的結果在 `node_result`（`present_mode`＝none／skip／full／partial、`present_rect`、`partial_n`），Linux 版 C 節點的 `cycle` 那一行和模擬節點的 `cycle()` 回傳同樣的欄位（`present`、`rect`、`partial_n`），測試用它們逐輪對照（`tests/test_epd_refresh.py`）。

