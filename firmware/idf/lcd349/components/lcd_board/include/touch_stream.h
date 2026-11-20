#pragma once
// 觸控事件流：把「去彈跳後的按下／放開」加上座標，整理成 down、move（節流）、up、tap（純函式，沒有 IDF 依賴；
// tests/test_touch_stream.py 用 gcc 編來驗，sim/touchstream.py 是同規則的 Python 版，測試對同一串輸入逐筆比對）。
//
// 為什麼要有：Touch Bar v2 的滑桿、清單、滑動確認都要拖曳事件，舊版只報 tap（按下當下）和 up。
// 規則：
//   - 每次接觸依序送 down、0 或多個 move、up；去彈跳照 touch_debounce.h（抖動不會變成成對的 down／up）。
//   - move 節流：距上一筆送出的 down／move 至少 EW_TS_MOVE_MIN_MS，而且位移（歐氏距離）至少 EW_TS_MOVE_MIN_PX 才送。
//     所以最壞情況一秒 20 個 move，再加每次接觸的 down、up、tap 各一個。最後一個沒送出的位置由 up 帶出去。
//   - 整段接觸的最大位移 < EW_TS_TAP_MAX_PX 且從按下到最後一次有接觸 < EW_TS_TAP_MAX_MS：up 之後另送一個 tap
//     （座標是按下的位置；相容只認 tap 的舊 app）。
//   - 「吃掉」（ew_ts_swallow）：待命中叫醒這一輪的那一次接觸，整段不交給 app：之後的 move、tap 都不送，
//     up 照出（swallowed＝1），只給 touch_wake.h 記「已放開」，呼叫端不可以把它送出去。
// 一次 poll 最多回一個事件；up 之後的 tap 存在狀態裡，下一次 poll 先回它。
#include <stdint.h>

#include "touch_debounce.h"

#ifdef __cplusplus
extern "C" {
#endif

#define EW_TS_MOVE_MIN_MS 50u
#define EW_TS_MOVE_MIN_PX 4
#define EW_TS_TAP_MAX_PX 8
#define EW_TS_TAP_MAX_MS 400u

enum { EW_TS_NONE = 0, EW_TS_TAP = 1, EW_TS_DOWN = 2, EW_TS_MOVE = 3, EW_TS_UP = 4 }; /* 和契約的 TouchKind 同數字 */

typedef struct {
    int kind;
    int x, y;
    int swallowed; /* 1＝這是被吃掉的那次接觸的 up：只給 touch_wake.h，不送出 */
} ew_ts_event;

typedef struct {
    ew_touch_deb deb;
    int active;    /* 有一次報過 down 的接觸進行中 */
    int swallow;
    int x, y;      /* 最近一次有接觸的座標 */
    int down_x, down_y;
    uint32_t down_ms, last_contact_ms;
    int max_d2;    /* 這次接觸離按下點最遠的距離平方 */
    int sent_x, sent_y;
    uint32_t sent_ms;
    int tap_pending;
    int tap_x, tap_y;
} ew_touch_stream;

static inline void ew_ts_init(ew_touch_stream *s)
{
    ew_td_init(&s->deb);
    s->active = 0;
    s->swallow = 0;
    s->x = s->y = s->down_x = s->down_y = 0;
    s->down_ms = s->last_contact_ms = 0;
    s->max_d2 = 0;
    s->sent_x = s->sent_y = 0;
    s->sent_ms = 0;
    s->tap_pending = 0;
    s->tap_x = s->tap_y = 0;
}

/* 把目前進行中的接觸標成「吃掉」（沒有進行中的接觸就不動作）。 */
static inline void ew_ts_swallow(ew_touch_stream *s)
{
    if (s->active) {
        s->swallow = 1;
    }
}

static inline int ew_ts_d2(int ax, int ay, int bx, int by)
{
    return (ax - bx) * (ax - bx) + (ay - by) * (ay - by);
}

static inline int ew_ts_out(ew_ts_event *o, int kind, int x, int y, int swallowed)
{
    o->kind = kind;
    o->x = x;
    o->y = y;
    o->swallowed = swallowed;
    return 1;
}

/* contact：這一次讀有沒有接觸點，(x, y) 是場景座標（沒接觸時忽略）。有事件回 1 並填 out，沒有回 0。 */
static inline int ew_ts_poll(ew_touch_stream *s, int contact, int x, int y, uint32_t now_ms, ew_ts_event *out)
{
    int ev;

    if (s->tap_pending) {
        s->tap_pending = 0;
        return ew_ts_out(out, EW_TS_TAP, s->tap_x, s->tap_y, 0);
    }
    if (contact) {
        s->x = x;
        s->y = y;
    }
    ev = ew_td_step(&s->deb, contact ? 1 : 0, now_ms);
    if (ev == EW_TD_TAP) { /* 去彈跳的「按下」邊緣 */
        s->active = 1;
        s->swallow = 0;
        s->down_x = s->sent_x = x;
        s->down_y = s->sent_y = y;
        s->down_ms = s->sent_ms = s->last_contact_ms = now_ms;
        s->max_d2 = 0;
        return ew_ts_out(out, EW_TS_DOWN, x, y, 0);
    }
    if (ev == EW_TD_UP) {
        if (!s->active) {
            return 0;
        }
        s->active = 0;
        if (s->swallow) {
            s->swallow = 0;
            return ew_ts_out(out, EW_TS_UP, s->x, s->y, 1);
        }
        if (s->max_d2 < EW_TS_TAP_MAX_PX * EW_TS_TAP_MAX_PX && (uint32_t)(s->last_contact_ms - s->down_ms) < EW_TS_TAP_MAX_MS) {
            s->tap_pending = 1;
            s->tap_x = s->down_x;
            s->tap_y = s->down_y;
        }
        return ew_ts_out(out, EW_TS_UP, s->x, s->y, 0);
    }
    if (contact && s->active) {
        const int d2 = ew_ts_d2(x, y, s->down_x, s->down_y);

        s->last_contact_ms = now_ms;
        if (d2 > s->max_d2) {
            s->max_d2 = d2;
        }
        if (!s->swallow && (uint32_t)(now_ms - s->sent_ms) >= EW_TS_MOVE_MIN_MS &&
            ew_ts_d2(x, y, s->sent_x, s->sent_y) >= EW_TS_MOVE_MIN_PX * EW_TS_MOVE_MIN_PX) {
            s->sent_x = x;
            s->sent_y = y;
            s->sent_ms = now_ms;
            return ew_ts_out(out, EW_TS_MOVE, x, y, 0);
        }
    }
    return 0;
}

#ifdef __cplusplus
}
#endif
