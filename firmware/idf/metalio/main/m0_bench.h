/* M0 排版試驗（SPEC-METALIO §11-2、docs/metalio-m0-bench.md）：在裝置上把一段固定的 600 字中文斷行、排成 480×800 一頁，
 * 每個字一個 mask 元素交給場景渲染器畫進 framebuffer，量各段時間與記憶體。試驗程式：Kconfig EW_M0_BENCH 預設關。 */
#ifndef M0_BENCH_H
#define M0_BENCH_H

#include <stddef.h>
#include <stdint.h>

#include <weave_scene.h>

#include "ew_font.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---- 版面（純函式，主機上也編得過：tests/test_metalio_m0.py） */
#define M0_PAGE_W 480
#define M0_PAGE_H 800
#define M0_MARGIN_X 20  /* 左右各留 20：一行 22 個全形字；標點可以掛在右邊界外一格（避頭點） */
#define M0_MARGIN_Y 16
#define M0_LINE_H 25    /* 20 px 的字、行距 5（試驗用 20 px 字型，見 docs/metalio-m0-bench.md） */
#define M0_MAX_ELEMENTS 1024

typedef struct {
    unsigned chars;        /* 排進去的字數（不含換行） */
    unsigned missing;      /* 字型裡沒有的字（不畫、照字距前進） */
    unsigned lines;
    unsigned elements;     /* 有墨的字＝mask 元素個數 */
    unsigned hanging;      /* 掛在行尾外的標點個數 */
    int truncated;         /* 1＝頁面放不下，後面的字沒排 */
    unsigned max_right_px; /* 最右邊的像素 x（含）＋1 */
    unsigned bottom_px;    /* 最下面的像素 y（含）＋1 */
} m0_layout_stats;

/* 這一頁的原文（UTF-8，段落之間 '\n'）：tools/ewfont.py m0-text 從 docs/metalio-m0-bench.md 產生（/var/tmp/m0_text.c，不進 git）。 */
extern const char m0_text[];

/* UTF-8 的下一個碼點；回傳用了幾個位元組，壞掉的序列回 0。 */
unsigned m0_utf8_next(const uint8_t *s, size_t n, uint32_t *cp);

/* 這個碼點不能出現在行首（逗號、句號、頓號、分號、冒號、驚嘆號、問號、右括號與右引號）。 */
int m0_no_line_start(uint32_t cp);

/* 用字型 f 把 text（UTF-8，'\n' 換段）從第 skip 個字元起排成一頁，寫進 els（最多 cap 個），回傳版面統計。
 * 每個字一個 mask 元素（點陣是 ew_font 的外框，位置＝筆位置＋x_off／y_off）。 */
m0_layout_stats m0_layout(const ew_font *f, const char *text, unsigned skip, weave_element *els, unsigned cap);

/* ---- 在裝置上跑（ESP-IDF 才有；主機測試用 M0_HOST 把它排除） */
typedef struct {
    uint32_t rotate_ms, send_ms, busy_ms;
    int ok;
} m0_present_stats;

typedef struct {
    uint8_t *fb;                  /* 場景的 framebuffer：480×800，每像素 1 byte（palette 索引） */
    const weave_spec *spec;       /* 板子的場景規格（會複製一份把 max_elements 調高） */
    void *ctx;
    /* 把 fb 交給面板（partial＝0 整頁、1 局部），填各段時間；回 0 成功 */
    int (*present)(void *ctx, int partial, m0_present_stats *out);
} m0_bench_env;

void m0_bench_run(const m0_bench_env *env);

#ifdef __cplusplus
}
#endif

#endif
