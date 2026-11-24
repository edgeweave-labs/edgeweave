// 電源（T4）：把板子層（電源鍵、輸入活動、VBUS、light sleep、關機）和系統層的電源政策（firmware/ew_system/power_policy）接起來的迴圈。
// 一個 task，每 250 ms 看一次：電源鍵事件（短按＝進待機／叫醒、按住 3 秒＝關機）、閒置多久、USB、OTA，然後照政策決定。
// 待機畫面是 T8 的事（待機只是「狀態」，畫面保留最後一頁）。關機畫面（按鍵用途、時間、電量，無 QR）、待機之後的深睡與低電量關機是 T10：
// 畫面在 firmware/ew_system/metalio/shutdown_screen.c，規則在 firmware/ew_system/power_policy.c，這裡只接硬體。
#pragma once

#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif

#include "node_core.h"

#if !CONFIG_EW_RESCUE_IMAGE
// 啟動電源 task。board 是節點的板子描述（關機畫面用它的場景規格）；n 是節點核心（問「Hub 說沒有更多了嗎」，node_hub_settled；可為 NULL＝只用時間上限）；
// drop_link 在 light sleep 前呼叫，讓平台層關掉到 Hub 的連線（核心因此在睡前就結束這一輪，醒來後第一個等待就重連，不用等一個還活著的假連線逾時）；可為 NULL。
// nudge_reconnect 在醒來、Wi-Fi 重新啟動之後呼叫，叫核心立刻重連（不要等它睡眠剩下的時間；light sleep 時 FreeRTOS 的 tick 不前進）；可為 NULL。
void power_main_start(const node_board *board, node *n, void (*drop_link)(void), void (*nudge_reconnect)(void));
// 電源紀錄（自開機起累計；契約 PowerRecord）：app_main 掛在 node 平台函式表的 power_record，每次發 woke 時讀。任何 task 都可以呼叫。
void power_main_record(node_power_record *out);
// 同一份電源紀錄，不含互動延遲（lat 全 0、不取走）：系統層的 24 小時電源帳（ew_system 的 sys.status.power）讀它；woke 送的和它是同一組計數。任何 task 都可以呼叫。
void power_main_counters(node_power_record *out);
// Wi-Fi 現在是不是電源迴圈停著的（睡前停、解鎖或計時器醒來才開）：Wi-Fi 事件處理函式據此不去重連一個故意停著的 Wi-Fi（停的時候補上來的斷線事件、
// 開的時候的 STA_START 事件各自只有一個負責重連的人）。任何 task 都可以呼叫。
bool power_main_radio_off(void);
// 推來的 OTA 要不要現在收（node 平台的 ota_gate）：電量高於 30% 或插著電才收（ew_power_ota_allowed）；不收就回非 0、why 寫一句理由，node_core 回 `ota_deferred: <理由>`，Hub 晚點再來。任何 task 都可以呼叫。
int power_main_ota_gate(void *ctx, char *why, size_t cap);
#else
// 救援映像沒有電源政策（要一直醒著等 OTA）：空函式，app_main 不用 #if。
static inline void power_main_start(const node_board *board, node *n, void (*drop_link)(void), void (*nudge_reconnect)(void)) { (void)board; (void)n; (void)drop_link; (void)nudge_reconnect; }
static inline void power_main_record(node_power_record *out) { (void)out; }
static inline void power_main_counters(node_power_record *out) { (void)out; }
static inline bool power_main_radio_off(void) { return false; }
// 救援映像：什麼時候推來都收（它就是用來接 OTA 救回來的）。
static inline int power_main_ota_gate(void *ctx, char *why, size_t cap) { (void)ctx; (void)why; (void)cap; return 0; }
#endif

#ifdef __cplusplus
}
#endif
