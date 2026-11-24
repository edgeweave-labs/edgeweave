// 上電順序、電源腳（TCA9555）、電量計（BQ27220）、充電 IC（CX25601N）、震動馬達、SD 卡 DAT3。
// 順序和時序逐項照抄原廠建構子（metalio_e_ink_4_board.cc、metalio_io_expander.cc），偏差見 SOURCE.md。
#pragma once

#include <cstdint>

namespace board {

// 開機最前面呼叫（app_main 在 ew_compat_init 之後的第一件事）：建 I2C 匯流排、TCA9555（第一個寫入就把 USB_MUX_SEL 設高）、
// 電源腳、觸控重置、震動馬達、BQ27220、CX25601N、SD DAT3 上拉。任何一顆晶片讀不到都只記 log 並繼續；回傳 TCA9555 是否可用。
bool power_init();

// 各周邊有沒有在（power_init／touch_init 之後才有意義）
bool expander_present();
bool gauge_present();

// 電池電壓（mV）；讀不到回 0。電量計沒掛上時每 10 秒重試一次（原廠 GetBatteryLevel 的自癒節流）。
uint32_t battery_millivolts();
// 電池電流（mA，正＝充電）；讀不到回 false。
bool battery_current_ma(int16_t *ma);

// CPU 頻率（MHz）：原廠 power_hw_cpu_freq_set 一字不差——`esp_pm_configure({max_freq_mhz=mhz, min_freq_mhz=mhz, light_sleep_enable=false})`（固定頻率、不自動 light sleep、
// 不做動態調頻），mhz 下限 10。CONFIG_PM_ENABLE 沒開回 ESP_ERR_NOT_SUPPORTED。電源迴圈依電源政策（ew_power_cpu_mhz）的層呼叫。
// 偏差見 SOURCE.md 46。
int cpu_freq_set(int mhz);

// 自動 light sleep（偏差 58，sync 模式「即時」鎖著的時候）：Wi-Fi 連線保持（modem sleep，WIFI_PS_MIN_MODEM），CPU 沒事時由 esp_pm 自己 light sleep、Wi-Fi 的 beacon 叫醒它，連線不斷、不重連。
// 這是 ESP-IDF 文件唯一說可以在 light sleep 中維持 Wi-Fi 連線的做法；明確的 light_sleep（上面那個）一定要先停 Wi-Fi。on＝開、off＝關（cpu_freq_set 是原廠那一個呼叫、會把它關掉；電源迴圈下一輪的 modem_sleep(true) 再開）。
// 喚醒源：電源鍵（GPIO3，電平；它由按鍵 task 輪詢、沒有中斷處理函式，所以電平喚醒源醒著時沒有成本）。觸控 INT 不當喚醒源（它有中斷處理函式，電平型喚醒源會讓它在手指壓著時不停觸發），
// 手指的接觸在下一次 beacon 叫醒時被看到。回 0＝已是要的狀態；-1＝做不到（電源鍵被按著、CONFIG_PM_ENABLE 沒開、esp_pm 拒絕），狀態不變。
int modem_sleep(bool on);

// 有沒有外部供電（USB 或充電器）：唯一的判斷（偏差 51）。證據有三種，任一種成立就算：充電晶片 VBUS_STAT≠0（REG 0x1E bits[2:0]）、
// 充電狀態 CHG_STAT≠0（正在充）、USB-Serial/JTAG 收得到主機的 SOF（usb_serial_jtag_is_connected）；證據消失後撐 300 秒（metalio_logic.h 的 ml_usb_step）。
// 原廠關了 DPDM 自動偵測，VBUS_STAT 常為 0；充飽終止後 CHG_STAT 也是 0；所以單看 VBUS_STAT 會在接著電腦時回「沒有」。
// 結果快取 1 秒。
bool usb_present();

// light sleep（SPEC-METALIO §4.2；偏差見 SOURCE.md 22）。wake_mask 是 ML_WAKE_* 的組合（電源鍵 GPIO3、觸控 INT GPIO1、TCA9555 INT GPIO2、側鍵 GPIO0，全部低電位叫醒），
// timer_ms 是計時器叫醒（毫秒；1 ms 到 1 小時，超出會被夾住）。
// 睡前（照原廠 power_hw.cc:402-456）：面板鎖拿住（沒有刷新進行中、睡著時也沒人能刷）、I2C 閘門拿住（沒有交易做到一半）、先讀一次 TCA9555 輸入把 INT 放開、
// 充電維護任務暫停、EPD_RST 鎖在高電位（gpio_hold_en）、等序列輸出送完。醒來後（反順序）：放開鎖定、恢復充電任務、讀 TCA9555 清 INT、
// 把「叫醒的那一下」吃掉（board::input_after_wake）、觸控中斷恢復下降沿。MAIN_PWR 不關、TCA9555 輸出一個都不動（USB_MUX_SEL 保持高）。
// 回傳：0＝睡過（或因為電源鍵／側鍵正被按著而沒睡：那種情況 *woke_by 是被按著的那幾顆）；-1＝進不了 light sleep（鎖拿不到、被拒絕），沒睡。
// *woke_by＝ML_WAKE_* 的位元（哪個來源叫醒的）；0＝計時器。*slept_ms（可為 nullptr）＝真的睡著的毫秒（用 esp_timer 量 esp_light_sleep_start 前後；沒睡成是 0），電源紀錄的 asleep_ms 用它。
int light_sleep(uint32_t wake_mask, uint32_t timer_ms, uint32_t *woke_by, uint32_t *slept_ms = nullptr);

// The CPU sleeps while the panel works (SOURCE.md 53): light sleep with the panel's BUSY line (low = done), the power key and the touch INT as wake sources and max_ms as the longest wait.
// For the wait inside a refresh only (the caller holds the panel lock, the radio is off): it is the same sequence as light_sleep, but silent, and a wake by BUSY is the panel, not a person.
// Returns 0 when it slept and woke (the caller looks at BUSY again), -1 when it did not sleep (BUSY was already low, a key is held, a lock or the I2C gate was not free): the caller polls instead.
int busy_sleep(uint32_t max_ms);

// 深睡（SPEC-METALIO §4.2、計畫 T10；偏差見 SOURCE.md 41）：醒來＝重開機（回首頁，app 自己用 weave.store 存狀態）。wake_mask 是 ML_WAKE_* 的組合，只認電源鍵（GPIO3）與觸控 INT（GPIO1），
// ext1 任一為低就叫醒；已經是低電位的腳這一次不當喚醒源（不然一睡就醒、重開機迴圈）、電源鍵正按著或沒有電源鍵可當喚醒源就不睡。
// 睡前：面板鎖拿住（沒有刷新進行中）、I2C 閘門拿住、先讀一次 TCA9555 輸入放開 INT、觸控中斷停、EPD_RST 鎖在高電位並讓鎖撐過深睡（面板不會因腳位漂而被重置）、
// 兩個喚醒腳開 RTC 上拉（RTC_PERIPH 保持供電，內部上拉才有用）。MAIN_PWR 不關（觸控與 TCA9555 要醒著當喚醒源）、TCA9555 輸出一個都不動（USB_MUX_SEL 保持高）。
// 成功時不回來；回 -1＝沒睡（鎖拿不到、被按著的電源鍵、沒有喚醒源、或被拒絕），狀態已恢復，呼叫者過一陣子再試。
int deep_sleep(uint32_t wake_mask);

// 關機（SOURCE.md 偏差 24、25）。照原廠順序：BeginPowerOffLocked（觸控晶片先睡）→ PrepareForPowerOff（PA 關、MAIN_PWR 與 SCREEN_SOCKET_PWR 保持高）→ 關機畫面（呼叫者畫）→ PWR_KEY_PULSE。
// power_off_prepare 是前兩步（可重複呼叫）；畫面由呼叫者在它之後畫好、display_freeze；power_off_now 再做一次 prepare（已做過就跳過）然後送脈衝：高 100 ms／低 100 ms 反覆，
// 斷電就結束。**偏差**：脈衝反覆 10 秒還活著（USB 供電切不掉）就停脈衝、PWR_KEY 回到空閒高，只留 GPIO3 低電位喚醒進深睡（醒來＝開機）。永遠不寫低 TCA9555 P0.0（USB_MUX_SEL）。
void power_off_prepare();
[[noreturn]] void power_off_now();

// 震動馬達（GPIO44，高有效）：短震 ms 毫秒；ms 為 0 用原廠預設 35 ms。非阻塞。
void vibe_pulse(int ms);

}  // namespace board
