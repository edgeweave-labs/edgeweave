#pragma once
// 觸控讀取失敗時的退避與 log 降頻（純函式，沒有 IDF 依賴；tests/test_touch_diag.py 用 gcc 編來驗）。
//
// 為什麼要有：2026-11-19 真機觸控在 I2C 上沒有裝置回 ACK，輪詢每 20 ms 失敗一次，15 秒洗了 763 對錯誤 log，
// 把真正有用的訊息（掃描結果、BLE、畫面）全淹掉，也白白佔著 I2C 匯流排。
// 規則：失敗後下一次讀的間隔從 EW_TOUCH_BACKOFF_FIRST_MS 起每次加倍，最多 EW_TOUCH_BACKOFF_MAX_MS；
// 我們自己的 log 第一次失敗印一行，之後每 EW_TOUCH_LOG_EVERY_MS 最多一行（帶連續失敗的累計次數）；
// 讀成功就回到正常輪詢（間隔 0＝每次呼叫都讀），並回報這串失敗有多少次（呼叫端印一行「恢復」）。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EW_TOUCH_BACKOFF_FIRST_MS 40u
#define EW_TOUCH_BACKOFF_MAX_MS 5000u
#define EW_TOUCH_LOG_EVERY_MS 60000u

typedef struct {
    uint32_t interval_ms;  /* 目前的退避間隔；0＝沒在退避（正常輪詢） */
    uint32_t next_read_ms; /* 退避中，這個時間之前不要讀（毫秒，容許 32 位元繞回） */
    uint32_t fails;        /* 連續失敗次數（讀成功歸零） */
    uint32_t last_log_ms;  /* 上次印 log 的時間 */
    int logged;            /* 這串失敗印過 log 了嗎 */
} ew_touch_backoff;

static inline void ew_tb_init(ew_touch_backoff *s)
{
    s->interval_ms = 0;
    s->next_read_ms = 0;
    s->fails = 0;
    s->last_log_ms = 0;
    s->logged = 0;
}

/* 現在該讀嗎？ */
static inline int ew_tb_due(const ew_touch_backoff *s, uint32_t now_ms)
{
    if (s->interval_ms == 0) {
        return 1;
    }
    return (int32_t)(now_ms - s->next_read_ms) >= 0;
}

/* 讀失敗：拉長間隔。回 1＝這次該印 log（第一次、或距上次已滿 EW_TOUCH_LOG_EVERY_MS）。 */
static inline int ew_tb_fail(ew_touch_backoff *s, uint32_t now_ms)
{
    if (s->fails != 0xFFFFFFFFu) {
        s->fails++;
    }
    if (s->interval_ms == 0) {
        s->interval_ms = EW_TOUCH_BACKOFF_FIRST_MS;
    } else if (s->interval_ms >= EW_TOUCH_BACKOFF_MAX_MS / 2) {
        s->interval_ms = EW_TOUCH_BACKOFF_MAX_MS;
    } else {
        s->interval_ms *= 2;
    }
    s->next_read_ms = now_ms + s->interval_ms;
    if (!s->logged || (uint32_t)(now_ms - s->last_log_ms) >= EW_TOUCH_LOG_EVERY_MS) {
        s->logged = 1;
        s->last_log_ms = now_ms;
        return 1;
    }
    return 0;
}

/* 讀成功：回到正常輪詢。回傳這串失敗的次數（0＝本來就沒在失敗，呼叫端不必印恢復訊息）。 */
static inline uint32_t ew_tb_ok(ew_touch_backoff *s)
{
    uint32_t n = s->fails;
    ew_tb_init(s);
    return n;
}

#ifdef __cplusplus
}
#endif
