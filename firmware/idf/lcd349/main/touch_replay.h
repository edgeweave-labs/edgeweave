#pragma once
// 螢幕亮著時叫醒一輪的那次接觸：待命中先收下來，等這一輪的連線好了再依序補給 app（純函式，沒有 IDF 依賴；
// tests/test_touch_wake.py 用 gcc 編來驗）。
//
// 為什麼要有：Touch Bar v2 規定「關屏後第一下只喚醒，不觸發按鍵」，只有螢幕關著才吃掉（touch_stream.h 的 ew_ts_swallow）。
// 螢幕還亮著（待命、最後一個畫面還在）時按下去，人看得到鍵，這次接觸一定要交給 app：
// 但待命中 p_wired_wait 已經把 down 讀走了，連線好之前的 move／up／tap 也都在這裡讀走，所以先放進這個小佇列，
// p_touch 在一輪裡先把它依序吐完再讀即時的觸控。
// 只收「叫醒的那次接觸」：begin 之後收它的 down、move、up、up 之後緊接的 tap；之後第一個不是 tap 的事件（下一次接觸）就不收了，
// 所以抖動造成的後續成對 down／up 不會被補進來。滿了就丟最舊的 move（down／up／tap 不丟）。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EW_TRB_CAP 16

typedef struct {
    uint8_t kind[EW_TRB_CAP];
    int16_t x[EW_TRB_CAP], y[EW_TRB_CAP];
    int head, count;
    int active;    /* 正在收叫醒的那次接觸 */
    int after_up;  /* 已經收到它的 up，下一個若是 tap 還要收 */
} ew_touch_replay;

static inline void ew_trb_clear(ew_touch_replay *b)
{
    b->head = b->count = 0;
    b->active = b->after_up = 0;
}

/* 叫醒的那一下 down 來了（而且螢幕是亮著的）：清空、開始收。接著要把這個 down 本身也 feed 進來。 */
static inline void ew_trb_begin(ew_touch_replay *b)
{
    ew_trb_clear(b);
    b->active = 1;
}

static inline void ew_trb_push(ew_touch_replay *b, int kind, int x, int y)
{
    int i;

    if (b->count == EW_TRB_CAP) {
        for (i = 0; i < b->count; ++i) {            /* 滿了：丟最舊的 move */
            int j = (b->head + i) % EW_TRB_CAP;

            if (b->kind[j] == 3) {
                for (; i + 1 < b->count; ++i) {
                    int a = (b->head + i) % EW_TRB_CAP, c = (b->head + i + 1) % EW_TRB_CAP;

                    b->kind[a] = b->kind[c];
                    b->x[a] = b->x[c];
                    b->y[a] = b->y[c];
                }
                b->count--;
                break;
            }
        }
        if (b->count == EW_TRB_CAP) {
            return;                                 /* 全是 down／up／tap（不會發生）：丟新的 */
        }
    }
    i = (b->head + b->count) % EW_TRB_CAP;
    b->kind[i] = (uint8_t)kind;
    b->x[i] = (int16_t)x;
    b->y[i] = (int16_t)y;
    b->count++;
}

/* 待命中讀到的每個（沒被吃掉的）觸控事件都 feed 進來；只有在收的時候才會留下。 */
static inline void ew_trb_feed(ew_touch_replay *b, int kind, int x, int y)
{
    if (!b->active) {
        return;
    }
    if (b->after_up) {
        b->after_up = 0;
        b->active = 0;                              /* up 之後的第一個事件：是 tap 就收這一個，然後結束；不是就是下一次接觸 */
        if (kind == 1) {
            ew_trb_push(b, kind, x, y);
        }
        return;
    }
    ew_trb_push(b, kind, x, y);
    if (kind == 4) {
        b->after_up = 1;
    }
}

/* p_touch 用：有就取一個（先進先出）回 1。 */
static inline int ew_trb_pop(ew_touch_replay *b, int *kind, int *x, int *y)
{
    if (b->count == 0) {
        return 0;
    }
    *kind = b->kind[b->head];
    *x = b->x[b->head];
    *y = b->y[b->head];
    b->head = (b->head + 1) % EW_TRB_CAP;
    b->count--;
    return 1;
}

#ifdef __cplusplus
}
#endif
