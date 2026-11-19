#pragma once
// 觸控的「按下／放開」去彈跳（純函式，沒有 IDF 依賴；tests/test_ble_session_ota.py 用 gcc 編來驗）。
//
// 為什麼要有：AXS15231B 沒接 INT 腳、靠輪詢讀；手指壓著不動或晶片回報不穩時，每一次讀有時有點、有時沒有，
// 原本每個沒點的讀都被當成「放開」、下一個有點的讀又是一次「按下」：2026-11-19 真機的 Hub trace 在 OTA 的兩秒內收到
// 同一個座標 (595,171) 的 tap／up 二十多對（兩次的時間間隔連毫秒都一樣）。每個事件要送兩個 BLE frame，
// 而且待命中的 p_wired_wait 每個事件都會喚醒一輪完整的 session。
// 規則：有接觸就是按下（第一次報一個 tap）；沒接觸要連續 EW_TOUCH_UP_AFTER_MS 才算放開（報一個 up）；
// 兩個 tap 之間至少 EW_TOUCH_TAP_MIN_GAP_MS（再快的重按就併成一次，人按不到這麼快）。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EW_TOUCH_UP_AFTER_MS 120u
#define EW_TOUCH_TAP_MIN_GAP_MS 250u

enum { EW_TD_NONE = 0, EW_TD_TAP = 1, EW_TD_UP = 4 }; /* 和契約的 TouchKind 同數字（tap＝1、up＝4） */

typedef struct {
    int down;                  /* 目前算不算按著 */
    int absent;                /* 按著的期間，現在是不是在「沒接觸」的計時中 */
    uint32_t absent_since_ms;
    uint32_t last_tap_ms;
    int have_tap;
    int muted;                 /* 這次按下是被併掉的重按：它的 up 也不報（沒有對應的 tap） */
} ew_touch_deb;

static inline void ew_td_init(ew_touch_deb *s)
{
    s->down = 0;
    s->absent = 0;
    s->absent_since_ms = 0;
    s->last_tap_ms = 0;
    s->have_tap = 0;
    s->muted = 0;
}

/* contact：這一次讀有沒有接觸點。回 EW_TD_TAP／EW_TD_UP／EW_TD_NONE（毫秒時間容許 32 位元繞回）。 */
static inline int ew_td_step(ew_touch_deb *s, int contact, uint32_t now_ms)
{
    if (contact) {
        s->absent = 0;
        if (s->down) {
            return EW_TD_NONE; /* 一直按著（或抖了一下又回來）：不是新的事件 */
        }
        s->down = 1;
        if (s->have_tap && (uint32_t)(now_ms - s->last_tap_ms) < EW_TOUCH_TAP_MIN_GAP_MS) {
            s->muted = 1;
            return EW_TD_NONE; /* 太快的重按：算同一次 */
        }
        s->muted = 0;
        s->have_tap = 1;
        s->last_tap_ms = now_ms;
        return EW_TD_TAP;
    }
    if (!s->down) {
        return EW_TD_NONE;
    }
    if (!s->absent) {
        s->absent = 1;
        s->absent_since_ms = now_ms;
        return EW_TD_NONE;
    }
    if ((uint32_t)(now_ms - s->absent_since_ms) >= EW_TOUCH_UP_AFTER_MS) {
        s->down = 0;
        s->absent = 0;
        if (s->muted) {
            s->muted = 0;
            return EW_TD_NONE;
        }
        return EW_TD_UP;
    }
    return EW_TD_NONE;
}

#ifdef __cplusplus
}
#endif
