#pragma once
// 有線待命中「要不要為 BLE 重跑一輪」的判斷（純函式，沒有 IDF 依賴；tests/test_ble_followup.py 用 gcc 編來驗）。
//
// 為什麼要有：BlueZ 對已 trusted 的裝置會在背景自動重連，NimBLE（NVS persist）從 bond 還原 CCCD，
// 板子一開機就看到「link 在線、已訂閱」。但「已訂閱」不等於「bridge 準備好」——開機第一輪的 HELLO 送出時
// bridge 還在退避，沒人讀，session 開不起來；之後 bridge 接上同一條 link（link 世代沒變），
// BlueZ 重寫同一個 CCCD 值 NimBLE 也不會再發 SUBSCRIBE 事件，板子就一直待命（2026-11-19 真機）。
// 所以不看訂閱事件，改成：這條 link 還沒成功開過 session，就每隔 EW_BLE_RETRY_MS 重跑一輪；成功過就不再重試。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 間隔 10 秒：bridge 的重連退避最多幾秒，再短就是白吵 Hub（每輪要送 HELLO、等 5 秒逾時）；再長開機後補不起來太久。 */
#define EW_BLE_RETRY_MS 10000u

/* link_ready：連著且 Control＋Reliable 都訂閱了。
 * session_on_this_link：上一輪用的就是現在這條 link（g_ble 為真且世代相同）。
 * link_gen／ok_gen：現在這條 link 的世代／最近一次成功開過 session 的 link 世代（0＝還沒有；世代從 1 起算）。
 * last_try_ms／now_ms：上次為這條 link 開始嘗試的時間／現在（毫秒，容許 32 位元繞回）。
 * 回 1＝該重跑一輪。 */
static inline int ble_standby_wake_due(int link_ready, int session_on_this_link, uint32_t link_gen, uint32_t ok_gen,
                                       uint32_t last_try_ms, uint32_t now_ms)
{
    if (!link_ready) {
        return 0;
    }
    if (!session_on_this_link) {
        return 1; /* 新的 link（bridge 剛連上；或舊的斷了、重連快過上一輪收尾）：馬上跑一輪 */
    }
    if (link_gen == ok_gen) {
        return 0; /* 這條 link 已經成功開過 session：不再重試，免得每 10 秒吵 Hub */
    }
    return (uint32_t)(now_ms - last_try_ms) >= EW_BLE_RETRY_MS;
}

/* ---- 待命中「這一輪結束到下一輪開始」之間的最短間隔（所有自動喚醒共用）
 *
 * 為什麼要有：2026-11-19 真機，待命中的板子每 ~130 ms 就為觸控抖動重跑一整輪 BLE session（221 次／35 秒），每輪都在 25 ms 內失敗：
 * 失敗的輪次之間完全沒有退避。上一個 session 在 Hub／bridge 那頭的殘餘 frame 還在路上（往返要幾十毫秒），新的一輪就開始了，
 * 殘餘 frame 又打斷新的一輪，互相製造下一次失敗。
 * 規則：上一輪成功 → 至少隔 EW_WAKE_MIN_GAP_MS；上一輪失敗 → 隔 EW_WAKE_BACKOFF_FIRST_MS 起每次加倍，上限 EW_WAKE_BACKOFF_MAX_MS。
 * bridge 剛連上的新 link 只受最短間隔限制（失敗是上一條 link 的事，不該拖慢新 link 的第一輪）。
 * 人下的指令（序列魔術字、按 BOOT）不受這個限制。 */
#define EW_WAKE_MIN_GAP_MS 300u
#define EW_WAKE_BACKOFF_FIRST_MS 1000u
#define EW_WAKE_BACKOFF_MAX_MS 30000u

static inline uint32_t ew_wake_min_gap_ms(uint32_t fail_streak, int new_link)
{
    uint32_t gap = EW_WAKE_BACKOFF_FIRST_MS;
    uint32_t k;

    if (fail_streak == 0 || new_link) {
        return EW_WAKE_MIN_GAP_MS;
    }
    for (k = 1; k < fail_streak && gap < EW_WAKE_BACKOFF_MAX_MS; ++k) {
        gap *= 2u;
    }
    return gap < EW_WAKE_BACKOFF_MAX_MS ? gap : EW_WAKE_BACKOFF_MAX_MS;
}

/* 現在可以為自動喚醒（觸控、BLE 重試、新 link）再跑一輪嗎？cycle_end_ms：上一輪結束（進入待命）的時間。 */
static inline int ew_wake_allowed(uint32_t now_ms, uint32_t cycle_end_ms, uint32_t fail_streak, int new_link)
{
    return (uint32_t)(now_ms - cycle_end_ms) >= ew_wake_min_gap_ms(fail_streak, new_link);
}

#ifdef __cplusplus
}
#endif
