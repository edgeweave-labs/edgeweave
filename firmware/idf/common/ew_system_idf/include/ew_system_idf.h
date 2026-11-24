/* 裝置端系統層的 ESP-IDF 黏合：把 ew_system（可攜 C）接上 FreeRTOS、PSRAM、esp_timer 與韌體內嵌的字型，並起 ui task。
 * 板子的輸入（按鍵、觸控）與狀態（電量、Wi-Fi）由呼叫的板子專案提供；這裡不認識任何板子。 */
#ifndef EW_SYSTEM_IDF_H
#define EW_SYSTEM_IDF_H

#include "ew_system.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    node *node;                                          /* 已經 node_init 過的節點 */
    const ew_shell *shell;                               /* 這台裝置的描述（鍵、鎖定畫面的版面、電源的數字、救援組合鍵；ew_shell.h）：必填，要活到系統層結束 */
    void (*status)(void *ctx, ew_status *out);           /* 電量、Wi-Fi、開機次數…（可為 NULL） */
    void *status_ctx;
    int (*power)(void *ctx, node_power_record *out);     /* 電源紀錄（和 woke.power 同一份，不取走延遲統計；status_ctx 當 ctx）；NULL＝沒有 24 小時電源資料（sys.status.power） */
    int boot;                                            /* EW_BOOT_*：這次開機的原因（power_policy.h；不給＝不明＝鎖著開機） */
    int (*lock_load)(void *ctx);                         /* 重開機前最後的鎖定狀態（1／0／-1 不知道）；可為 NULL */
    void (*lock_store)(void *ctx, int locked);           /* 鎖定狀態變了就存（要撐過軟體重開機）；可為 NULL */
    int (*haptic)(int ms);                               /* 震動馬達（板子有才給；NULL＝沒有 haptic.pulse）；回 0＝成功 */
    int (*sd_mount)(const char *mount_point);            /* SD 卡掛到 mount_point（板子有 SD 槽才給；NULL＝沒有 SD）；回 0＝掛上了。在 ui task 開機時呼叫一次，卡不在回非 0 也沒關係 */
} ew_system_idf_cfg;

/* 建立系統層並啟動 ui task（內部 RAM 堆疊 24 KB；Lua 的 C 堆疊深度不能放 PSRAM，Lua heap 與緩衝放 PSRAM）。ui task 開首頁之後
 * 一直跑 ew_system_step。失敗回 NULL。可以從任何 task 呼叫投遞函式（ew_system_post_key 等）。 */
ew_system *ew_system_idf_start(const ew_system_idf_cfg *cfg);

#ifdef __cplusplus
}
#endif
#endif
