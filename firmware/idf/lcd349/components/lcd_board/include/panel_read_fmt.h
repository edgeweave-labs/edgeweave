#pragma once
// 面板讀回（AXS15231B 診斷暫存器）的解讀與 log 格式。純函式，沒有 IDF 依賴；tests/test_panel_readback.py 用 gcc 編來驗。
// 位元定義出處：AXS15231B 資料手冊 V0.5（https://files.waveshare.com/wiki/common/AXS15231B_Datasheet_V0.5.pdf）
//   §3.2.2.13 ICI(04h)：4 個參數（製造商、驅動版本、驅動 ID、保留）——指令表寫 3 個、內文寫 4 個，這裡讀 4 個
//   §3.2.2.15 RDDST(09h)：4 個參數（見 ew_panel_decode_line）
//   §3.2.2.16 RDDPM(0Ah)：D7 booster_en、D6 idle_mode、D5 partial_en、D4 pwr_on（sleep out）、D3 normal_dsp_en、D2 dsp_on
//   §3.2.2.17 RDDMADCTL(0Bh)：D7 MY D6 MX D5 MV D4 ML D3 RGB D2 MH（36h 的讀回）
//   §3.2.2.18 RDDCOLMOD(0Ch)：D6:D4 rgb_format、D2:D0 itf_format（3Ah 的讀回；預設 0x55＝16 bit）
// log 一律以 "panel-read stage=<階段> " 開頭，序列埠 grep "panel-read" 就是全部。
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t id[4];    /* 04h */
    uint8_t st[4];    /* 09h */
    uint8_t pm;       /* 0Ah */
    uint8_t madctl;   /* 0Bh */
    uint8_t colmod;   /* 0Ch */
} ew_panel_regs;

#define EW_PANEL_REGS_BYTES 11

static inline void ew_panel_flatten(const ew_panel_regs *r, uint8_t out[EW_PANEL_REGS_BYTES])
{
    for (int i = 0; i < 4; ++i) {
        out[i] = r->id[i];
        out[4 + i] = r->st[i];
    }
    out[8] = r->pm;
    out[9] = r->madctl;
    out[10] = r->colmod;
}

/* 全部位元組都是 0x00 或都是 0xFF＝晶片沒有回應（MISO 浮接或被拉住）。
 * 活著的晶片至少 RDDCOLMOD 預設是 0x55、RDDST 的第二個參數預設是 0x50，不會整組都是同一個值。 */
static inline int ew_panel_silent(const ew_panel_regs *r)
{
    uint8_t b[EW_PANEL_REGS_BYTES];
    ew_panel_flatten(r, b);
    int zeros = 0, ones = 0;
    for (int i = 0; i < EW_PANEL_REGS_BYTES; ++i) {
        zeros += (b[i] == 0x00);
        ones += (b[i] == 0xFF);
    }
    return zeros == EW_PANEL_REGS_BYTES || ones == EW_PANEL_REGS_BYTES;
}

static inline const char *ew_panel_onoff(int v) { return v ? "on" : "off"; }

/* RDDPM：D4 sleep out、D2 display on。 */
static inline int ew_panel_sleep_out(const ew_panel_regs *r) { return (r->pm >> 4) & 1; }
static inline int ew_panel_display_on(const ew_panel_regs *r) { return (r->pm >> 2) & 1; }

static inline const char *ew_panel_bpp(uint8_t itf)
{
    switch (itf & 7) {
    case 5: return "16bpp-RGB565";
    case 6: return "18bpp-RGB666";
    case 7: return "24bpp-RGB888";
    case 3: return "12bpp";
    case 1: return "3bpp";
    default: return "other";
    }
}

/* "panel-read stage=after-init mode=03 RDDID=00 00 00 00 RDDST=80 50 00 40 RDDPM=1c RDDMADCTL=00 RDDCOLMOD=55" */
static inline int ew_panel_raw_line(char *out, size_t cap, const char *stage, const char *mode, const ew_panel_regs *r)
{
    if (cap == 0) {
        return 0;
    }
    int n = snprintf(out, cap,
                     "panel-read stage=%s mode=%s RDDID=%02x %02x %02x %02x RDDST=%02x %02x %02x %02x RDDPM=%02x "
                     "RDDMADCTL=%02x RDDCOLMOD=%02x",
                     stage, mode, r->id[0], r->id[1], r->id[2], r->id[3], r->st[0], r->st[1], r->st[2], r->st[3], r->pm,
                     r->madctl, r->colmod);
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)n < cap ? n : (int)cap - 1;
}

/* "panel-read stage=after-init decode: RDDPM sleep=out display=on normal=on partial=off idle=off booster=on |
 *  RDDST sleep=out display=on itf=16bpp-RGB565 | MADCTL=0x00 | COLMOD=0x55 itf=16bpp-RGB565"
 * RDDST 的位置（§3.2.2.15）：par0 D7 booster、D6..D2 my mx mv ml bgr；par1 D6:D4 itf_format、D3 idle、D2 partial、D1 pwr_on、D0 normal；
 * par2 D5 src_inv、D2 dsp_on、D1 tear_on。 */
static inline int ew_panel_decode_line(char *out, size_t cap, const char *stage, const ew_panel_regs *r)
{
    if (cap == 0) {
        return 0;
    }
    int n = snprintf(out, cap,
                     "panel-read stage=%s decode: RDDPM sleep=%s display=%s normal=%s partial=%s idle=%s booster=%s | "
                     "RDDST sleep=%s display=%s itf=%s | MADCTL=0x%02x | COLMOD=0x%02x itf=%s",
                     stage, ew_panel_sleep_out(r) ? "out" : "in", ew_panel_onoff(ew_panel_display_on(r)),
                     ew_panel_onoff((r->pm >> 3) & 1), ew_panel_onoff((r->pm >> 5) & 1), ew_panel_onoff((r->pm >> 6) & 1),
                     ew_panel_onoff((r->pm >> 7) & 1), ((r->st[1] >> 1) & 1) ? "out" : "in",
                     ew_panel_onoff((r->st[2] >> 2) & 1), ew_panel_bpp((uint8_t)((r->st[1] >> 4) & 7)), r->madctl, r->colmod,
                     ew_panel_bpp(r->colmod & 7));
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)n < cap ? n : (int)cap - 1;
}

/* 結論一行：
 *   verdict=no-response  所有位元組都是 0x00 或都是 0xFF，晶片沒回應（不能用來判斷顯示狀態）
 *   verdict=awake        有回應，而且 RDDPM 顯示 sleep out＋display on：面板活著、開著；畫面還是黑就去查背光、像素資料、ALL PIXELS OFF(0x22)
 *   verdict=asleep       有回應，但 sleep in 或 display off：初始化沒有套用到 */
static inline const char *ew_panel_verdict(const ew_panel_regs *r)
{
    if (ew_panel_silent(r)) {
        return "no-response";
    }
    return (ew_panel_sleep_out(r) && ew_panel_display_on(r)) ? "awake" : "asleep";
}

static inline int ew_panel_verdict_line(char *out, size_t cap, const char *stage, const ew_panel_regs *r)
{
    if (cap == 0) {
        return 0;
    }
    const char *v = ew_panel_verdict(r);
    const char *why = v[0] == 'n'   ? "all bytes 0x00 or all 0xFF: the chip is not answering reads"
                      : v[1] == 'w' ? "chip answers, sleep out and display on"
                                    : "chip answers, but sleep in or display off";
    int n = snprintf(out, cap, "panel-read stage=%s verdict=%s (%s)", stage, v, why);
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)n < cap ? n : (int)cap - 1;
}

#ifdef __cplusplus
}
#endif
