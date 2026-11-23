/* M0 排版試驗的點陣字型介面（docs/metalio-m0-bench.md）。實作由 tools/m0_font_subset.py 產生（/var/tmp/m0_font.c，不進 git）。 */
#ifndef M0_FONT_H
#define M0_FONT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 一個字：碼點、點陣在 m0_font_bitmaps 的位置、寬、高、字距（全形＝px、半形＝px/2）。字表依碼點排序（二分搜尋）。 */
typedef struct {
    uint32_t cp;
    uint32_t off;
    uint8_t w, h, adv, pad;
} m0_glyph;

extern const unsigned m0_font_px;
extern const unsigned m0_font_glyph_count;
extern const unsigned m0_font_bitmap_bytes;
extern const uint8_t m0_font_bitmaps[];  /* 1 bpp、MSB 在左、每列補齊到整個位元組、1＝墨：每字 ceil(w/8)*h 位元組 */
extern const m0_glyph m0_font_glyphs[];
extern const char m0_text[];             /* 這一頁的原文（UTF-8，段落之間 '\n'） */

#ifdef __cplusplus
}
#endif

#endif
