// 電源（T4）：把板子層（電源鍵、輸入活動、VBUS、light sleep、關機）和系統層的電源政策（firmware/ew_system/power_policy）接起來的迴圈。
// 一個 task，每 250 ms 看一次：電源鍵事件（短按＝進待機／叫醒、按住 3 秒＝關機）、閒置多久、USB、OTA，然後照政策決定。
// 待機畫面與動態關機畫面是之後的任務（T8、T10）：這一版待機只是「狀態」（畫面保留最後一頁），關機畫面是內建 ASCII 的 POWER OFF。
#pragma once

#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif

#include "node_core.h"

#if !CONFIG_EW_RESCUE_IMAGE
// 啟動電源 task。board 是節點的板子描述（關機畫面用它的場景規格）；drop_link 在 light sleep 前呼叫，讓平台層關掉到 Hub 的連線
// （核心因此在睡前就結束這一輪，醒來後第一個等待就重連，不用等一個還活著的假連線逾時）；可為 NULL。
void power_main_start(const node_board *board, void (*drop_link)(void));
#else
// 救援映像沒有電源政策（要一直醒著等 OTA）：空函式，app_main 不用 #if。
static inline void power_main_start(const node_board *board, void (*drop_link)(void)) { (void)board; (void)drop_link; }
#endif

#ifdef __cplusplus
}
#endif
