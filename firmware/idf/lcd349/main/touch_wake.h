#pragma once
// 待命中「這一下觸控算不算一個新的按下」（純函式，沒有 IDF 依賴；tests/test_touch_wake.py 用 gcc 編來驗）。
//
// 為什麼要有：2026-11-20 真機，owner 在觸控條點了三下之後，Hub trace 顯示節點每約 2 秒跑一整輪 session（boot_id 每輪都換），
// 持續好幾分鐘，板子沒有重開機：觸控喚醒不斷觸發新的一輪。去彈跳（touch_debounce.h）只擋住 120 ms 內的抖動，
// 手指壓著或觸控晶片斷斷續續回報時，每隔幾百毫秒就是一個「新的按下」，一輪結束後立刻又被叫醒。
// 規則：只有「完整放開之後的新按下」才叫醒一輪。
//   - 完整放開＝收到 up（去彈跳後沒接觸），而且之後安靜了 EW_TOUCH_REARM_QUIET_MS 沒有任何新的 down／up。
//     壓著不放（沒有 up）、或一直抖（down／up 之間不到這麼久）都不算放開。
//   - 一輪結束時觸控還在按著或在抖，這一輪的事件照樣餵進來（run 的過程中也要餵），所以結束時還沒放開就維持「未就緒」，
//     不會再觸發下一輪。
//   - 叫醒這一輪的那次接觸整段吃掉、不交給 app（Touch Bar v2：關屏後第一下只喚醒；touch_stream.h 的 ew_ts_swallow），
//     但它的 up 還是要餵進來讓這裡知道已放開；同一次接觸不會再開一輪。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EW_TOUCH_REARM_QUIET_MS 1000u

typedef struct {
    int down;             /* 最近一個事件是 down（還沒收到 up） */
    int have_event;
    uint32_t last_ms;     /* 最近一個 down／up 事件的時間 */
} ew_touch_wake;

static inline void ew_tw_init(ew_touch_wake *s)
{
    s->down = 0;
    s->have_event = 0;
    s->last_ms = 0;
}

/* 現在如果來一個新的按下，算不算「放開之後的新按下」 */
static inline int ew_tw_armed(const ew_touch_wake *s, uint32_t now_ms)
{
    if (s->down) {
        return 0;
    }
    return !s->have_event || (uint32_t)(now_ms - s->last_ms) >= EW_TOUCH_REARM_QUIET_MS;
}

/* 每一個去彈跳後的觸控事件都要餵進來（待命中與跑一輪的過程中都是，被吃掉的接觸的 up 也要）。
 * kind：2 down、4 up（其他：tap、move 忽略；tap 在 up 之後才來，不是新的按下）。
 * 回傳 1＝這是一個新的按下（可以叫醒一輪）；0＝不是（還沒放開、抖動中，或是 up）。 */
static inline int ew_tw_event(ew_touch_wake *s, int kind, uint32_t now_ms)
{
    int fresh = 0;

    if (kind == 2) {
        fresh = ew_tw_armed(s, now_ms);
        s->down = 1;
    } else if (kind == 4) {
        s->down = 0;
    } else {
        return 0;
    }
    s->have_event = 1;
    s->last_ms = now_ms;
    return fresh;
}

#ifdef __cplusplus
}
#endif
