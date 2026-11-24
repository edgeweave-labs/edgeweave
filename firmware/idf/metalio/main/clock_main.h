// 時鐘（T4）：開機用 PCF8563 的時間設系統時間（照原廠 MetalioPeriph_InitPcf8563），連上網路後 SNTP 對時並寫回 RTC，node_core 的 sys.clock.now 從這裡取時間。
// 時區固定 UTC+8（之後由系統設定改）；RTC 存本地時間（和原廠一樣），系統時間是真正的 UTC。
#pragma once

#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif

#include "node_core.h"

#if !CONFIG_EW_RESCUE_IMAGE
// 開機最前面（power_init 之後）呼叫一次：設時區、讀 RTC 設系統時間、啟動對時 task。沒有 RTC 或時間不可信都不影響開機，只是 source 會是 "none" 直到 SNTP 對上。
void clock_main_init(void);

// The wall clock in milliseconds since the Unix epoch (UTC), for the power loop to align its wake to the next minute boundary. Returns 0 when the time can be trusted (source rtc or sntp), -1 when it cannot.
int clock_main_epoch_ms(int64_t *epoch_ms);

// node_platform.clock_now 的實作（node_core 持鎖時呼叫；只讀系統時間，不碰 I2C）。
int clock_main_now(void *ctx, node_clock *out);
#else
// 救援映像不帶時鐘（它要一直醒著、不依賴時間；也不宣告 sys.clock）：空函式，app_main 不用 #if。
static inline void clock_main_init(void) {}
static inline int clock_main_now(void *ctx, node_clock *out) { (void)ctx; (void)out; return -1; }
static inline int clock_main_epoch_ms(int64_t *epoch_ms) { (void)epoch_ms; return -1; }
#endif

#ifdef __cplusplus
}
#endif
