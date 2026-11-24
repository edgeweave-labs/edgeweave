// 系統層與 Metalio 板子的接線（只有主映像：救援映像不編、不引用）。
// 板子層（按鍵、觸控、電量）→ 系統層的投遞函式；系統層 → node_core 的 hook；node_core 看不到系統層、板子層也看不到。
#pragma once

#include "ew_system.h"
#include "node_core.h"

#ifdef __cplusplus
extern "C" {
#endif

// 把系統層的 hook 掛到 node 的平台函式表上（node_init 之前呼叫）：on_publish、scene_gate、scene_stash，
// 以及「前景是遠端 app（Hub 上的 app 借了這塊螢幕）」時才有輸入的 poll_key／poll_touch。
void system_attach(node_platform *plat);

// node_init 之後：建立系統層、起輸入 task 與 ui task（首頁在 ui task 裡開）。回 0＝成功。
int system_start(node *n, const node_platform *plat);

// 前景是遠端 app（Hub 上的 app 借了這塊螢幕）時，輸入照舊經 node_core 發給 Hub：app_main 的 poll_key／poll_touch 從這裡取。
// key 是板子層的固定索引（ML_KEYIDX_*），由 app_main 換成「第幾顆 input.button」。沒有事件回 0。
int system_poll_remote_key(int *board_key, int *code);
int system_poll_remote_touch(int *kind, int *x, int *y);

// 電源迴圈（T4 的 power_main）與系統層：鎖定（待機頁）的唯一擁有者是系統層，電源迴圈只請求、只問，不自己記。
// system_request_lock: the idle timeout asks for the lock (the screen becomes the lock screen; a repeated request is not queued again).
// system_power_click: a short press of the power key. It is an input of the system layer like every other, judged when it is handled: it locks when the lock is off and unlocks (back to the previous page) when the lock is requested or on.
// It always toggles (keep_awake and OTA do not veto it). The power loop keeps no copy of the lock state for it. system_power_wake: the power key woke the CPU from light sleep: unlock if locked, never lock.
// The slider is judged by the system layer itself; the other keys are dropped while locked.
// system_timer_wake: the CPU woke at a minute boundary; the system layer draws the minute of the lock screen (C only: no app runs, no radio is needed).
// system_lock_redraw: a sync window ended; the lock screen app is started again so its widgets and battery show what the window brought, and the time of the last sync moves to now when the window reached the Hub.
// system_busy: the system layer still has a tick, a redraw or input to handle: the power loop does not sleep yet. system_lock_ticks: the minute ticks drawn since boot (the T0 count of the power record).
void system_request_lock(void);
void system_power_click(void);
void system_power_wake(void);
void system_timer_wake(void);
void system_lock_redraw(void);
// system_lock_pause_clock: the lock screen shows --:-- instead of the time (1) or the time again (0); the power loop asks before a deep sleep, when the clock cannot tick. system_lock_clock_paused: whether it is paused now.
void system_lock_pause_clock(int paused);
int system_lock_clock_paused(void);
int system_busy(void);
unsigned system_lock_ticks(void);
// 互動延遲（電源紀錄的 lat，契約 PowerRecord.lat）：take 取走自上一次成功回報以來的直方圖，commit 在 woke 送出之後歸零（ew_system.h）。系統層還沒起來：take 給全 0、commit 什麼都不做。任何 task 都可以呼叫。
void system_latency_take(node_lat_record *out);
void system_latency_commit(void);
// 鎖定狀態：EW_LOCK_OFF／EW_LOCK_PENDING（已請求、待機頁還沒畫好：不能睡）／EW_LOCK_ON；*since_ms（可為 NULL）＝這一次鎖定的開始時間（esp_timer 毫秒，和電源迴圈同一條時間軸）。
// 系統層還沒起來回 EW_LOCK_OFF。任何 task 都可以呼叫。
int system_lock_state(uint32_t *since_ms);
int system_keep_awake(void);   // 前景 app 要求保持清醒（sys.app.keep_awake，還沒到期）：電源迴圈餵給 ew_power_input.keep_awake
// 目前的按鍵對照表（實體鍵 → 語意）：電源迴圈畫關機畫面時讀它，標籤跟著用途變。系統層還沒起來就給預設。任何 task 都可以呼叫。
void system_keymap(ew_keymap *out);

// Wi-Fi 狀態變了（拿到 IP／斷線；Wi-Fi 事件的 task 呼叫）：首頁的狀態列與「本機」小格馬上更新，不等每分鐘的計時器。
void system_wifi_changed(int up);

// 系統設定「待機時間」（分鐘：1、3、10）：電源迴圈每一輪問一次，交給電源政策。系統層還沒起來時回預設值（3）。
unsigned system_standby_min(void);

// 系統設定「省電 › 同步」：EW_SYNC_*（power_policy.h）；電源迴圈每一輪問一次，交給電源政策（週期的數字只在 ew_power_sync_period_ms）。系統層還沒起來時回預設值。
int system_sync_mode(void);

// 關機畫面上方的裝置名稱（節點的顯示名稱；系統層還沒起來或沒有名稱＝"PDA"）。指標活到系統層結束。
const char *system_device_title(void);

#ifdef __cplusplus
}
#endif
