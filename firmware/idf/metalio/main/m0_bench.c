/* M0 排版試驗：斷行排版（純函式）＋在裝置上量時間與記憶體（ESP-IDF）。見 m0_bench.h 與 docs/metalio-m0-bench.md。 */
#include "m0_bench.h"

#include <stdio.h>
#include <string.h>

#include "weave_contract.h" /* WEAVE_ELEM_MASK */

#ifndef M0_HOST
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#endif

/* ---- 版面 */

const m0_glyph *m0_find_glyph(uint32_t cp)
{
    unsigned lo = 0, hi = m0_font_glyph_count;

    while (lo < hi) {
        const unsigned mid = (lo + hi) / 2u;
        if (m0_font_glyphs[mid].cp == cp) {
            return &m0_font_glyphs[mid];
        }
        if (m0_font_glyphs[mid].cp < cp) {
            lo = mid + 1u;
        } else {
            hi = mid;
        }
    }
    return NULL;
}

unsigned m0_utf8_next(const uint8_t *s, size_t n, uint32_t *cp)
{
    unsigned len, i;
    uint32_t v;

    if (n == 0u) {
        return 0u;
    }
    if (s[0] < 0x80u) {
        *cp = s[0];
        return 1u;
    }
    if ((s[0] & 0xE0u) == 0xC0u) {
        len = 2u;
        v = s[0] & 0x1Fu;
    } else if ((s[0] & 0xF0u) == 0xE0u) {
        len = 3u;
        v = s[0] & 0x0Fu;
    } else if ((s[0] & 0xF8u) == 0xF0u) {
        len = 4u;
        v = s[0] & 0x07u;
    } else {
        return 0u;
    }
    if (n < len) {
        return 0u;
    }
    for (i = 1u; i < len; i++) {
        if ((s[i] & 0xC0u) != 0x80u) {
            return 0u;
        }
        v = (v << 6) | (s[i] & 0x3Fu);
    }
    *cp = v;
    return len;
}

int m0_no_line_start(uint32_t cp)
{
    static const uint32_t set[] = {0xFF0C, 0x3002, 0x3001, 0xFF1B, 0xFF1A, 0xFF01, 0xFF1F, 0x300D, 0x300F, 0xFF09, 0x300B, 0x3009, 0x2026, 0x2014,
                                   ',', '.', ';', ':', '!', '?', ')'};
    unsigned i;

    for (i = 0; i < sizeof(set) / sizeof(set[0]); i++) {
        if (set[i] == cp) {
            return 1;
        }
    }
    return 0;
}

static int glyph_has_ink(const m0_glyph *g)
{
    const unsigned n = ((g->w + 7u) / 8u) * g->h;
    unsigned i;

    for (i = 0; i < n; i++) {
        if (m0_font_bitmaps[g->off + i] != 0u) {
            return 1;
        }
    }
    return 0;
}

typedef struct {
    unsigned x, y;
    int line_has_char;
    weave_element *els;
    unsigned cap;
    m0_layout_stats st;
} lay;

static int lay_newline(lay *l)   /* 換行；頁面放不下回 1 */
{
    l->x = M0_MARGIN_X;
    l->y += M0_LINE_H;
    l->st.lines++;
    l->line_has_char = 0;
    if (l->y + m0_font_px > M0_PAGE_H - M0_MARGIN_Y) {
        l->st.truncated = 1;
        return 1;
    }
    return 0;
}

static int lay_put(lay *l, uint32_t cp)   /* 放一個字；頁面放不下回 1 */
{
    const m0_glyph *g = m0_find_glyph(cp);
    const unsigned adv = g != NULL ? g->adv : m0_font_px;

    if (l->x + adv > M0_PAGE_W - M0_MARGIN_X && l->line_has_char) {
        if (m0_no_line_start(cp) && l->x + adv <= M0_PAGE_W) {
            l->st.hanging++;               /* 避頭點：標點掛在這一行行尾（右邊界外一格以內），不另起一行 */
        } else if (lay_newline(l)) {
            return 1;
        }
    }
    l->st.chars++;
    if (g == NULL) {
        l->st.missing++;
    } else if (glyph_has_ink(g)) {
        if (l->st.elements < l->cap) {
            weave_element *e = &l->els[l->st.elements];
            memset(e, 0, sizeof(*e));
            e->kind = WEAVE_ELEM_MASK;
            e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
            e->x = (int32_t)l->x;
            e->y = (int32_t)l->y;
            e->w = g->w;
            e->h = g->h;
            e->color = "black";
            e->bits = &m0_font_bitmaps[g->off];
            e->bits_len = ((g->w + 7u) / 8u) * g->h;
        }
        l->st.elements++;
    }
    l->x += adv;
    l->line_has_char = 1;
    if (l->x > l->st.max_right_px) {
        l->st.max_right_px = l->x;
    }
    if (l->y + m0_font_px > l->st.bottom_px) {
        l->st.bottom_px = l->y + m0_font_px;
    }
    return 0;
}

/* 排 s[from, to) 這一段的每個碼點；頁面放不下回 1 */
static int lay_feed(lay *l, const uint8_t *s, size_t from, size_t to)
{
    size_t i = from;

    while (i < to) {
        uint32_t cp = 0;
        const unsigned used = m0_utf8_next(s + i, to - i, &cp);

        if (used == 0u) {
            i++;
            continue;
        }
        i += used;
        if (cp == '\n') {
            if (lay_newline(l)) {
                return 1;
            }
        } else if (lay_put(l, cp)) {
            return 1;
        }
    }
    return 0;
}

m0_layout_stats m0_layout(const char *text, unsigned skip, weave_element *els, unsigned cap)
{
    lay l;
    const uint8_t *s = (const uint8_t *)text;
    const size_t n = strlen(text);
    size_t off = 0;
    unsigned k;

    memset(&l, 0, sizeof(l));
    l.x = M0_MARGIN_X;
    l.y = M0_MARGIN_Y;
    l.els = els;
    l.cap = cap;
    l.st.lines = 1u;
    for (k = 0; k < skip && off < n; k++) {   /* 第 skip 個碼點（含換行）的位元組位置 */
        uint32_t cp = 0;
        const unsigned used = m0_utf8_next(s + off, n - off, &cp);
        off += used != 0u ? used : 1u;
    }
    /* 從那裡排到結尾，再接回開頭那一段：同一段文字、字數不變，只是起點不同（試驗第二頁） */
    if (!lay_feed(&l, s, off, n)) {
        (void)lay_feed(&l, s, 0, off);
    }
    return l.st;
}

#ifndef M0_HOST

/* ---- 在裝置上量 */

static const char *TAG = "m0";

static void heap_line(const char *what, unsigned *free_i, unsigned *free_p)
{
    *free_i = (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
    *free_p = (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
    ESP_LOGI(TAG, "heap %s internal_free=%u internal_min=%u psram_free=%u psram_min=%u", what, *free_i,
             (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL), *free_p, (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM));
}

/* 排一頁、渲染、送面板；回 0 成功 */
static int one_page(const m0_bench_env *env, const weave_spec *spec, weave_element *els, unsigned skip, int partial, const char *tag)
{
    m0_present_stats ps = {0, 0, 0, 0};
    const int64_t t0 = esp_timer_get_time();
    const m0_layout_stats st = m0_layout(m0_text, skip, els, M0_MAX_ELEMENTS);
    const int64_t t1 = esp_timer_get_time();
    weave_scene sc = {"white", els, st.elements};
    const weave_status w = weave_render(spec, &sc, env->fb, (size_t)spec->width * (size_t)spec->height);
    const int64_t t2 = esp_timer_get_time();

    ESP_LOGI(TAG, "%s chars=%u missing=%u lines=%u elements=%u hanging=%u truncated=%d", tag, st.chars, st.missing, st.lines, st.elements, st.hanging, st.truncated);
    ESP_LOGI(TAG, "%s layout_us=%lld render_us=%lld render=%s", tag, (long long)(t1 - t0), (long long)(t2 - t1), weave_code_name(w.code));
    if (w.code != WEAVE_OK) {
        return -1;
    }
    if (env->present(env->ctx, partial, &ps) != 0 || !ps.ok) {
        ESP_LOGE(TAG, "%s present failed", tag);
        return -1;
    }
    ESP_LOGI(TAG, "%s rotate_ms=%u send_ms=%u busy_ms=%u mode=%s", tag, (unsigned)ps.rotate_ms, (unsigned)ps.send_ms, (unsigned)ps.busy_ms, partial ? "partial" : "full");
    return 0;
}

void m0_bench_run(const m0_bench_env *env)
{
    weave_spec spec = *env->spec;
    weave_element *els;
    unsigned in0, ip0, in1, ip1;

    spec.max_elements = M0_MAX_ELEMENTS;
    ESP_LOGI(TAG, "M0 bench start: glyphs=%u font_px=%u bitmap_bytes=%u", m0_font_glyph_count, m0_font_px, m0_font_bitmap_bytes);
    heap_line("before", &in0, &ip0);
    els = heap_caps_malloc(sizeof(weave_element) * M0_MAX_ELEMENTS, MALLOC_CAP_SPIRAM);
    if (els == NULL) {
        ESP_LOGE(TAG, "no PSRAM for the element array");
        return;
    }
    if (one_page(env, &spec, els, 0, 0, "page1") == 0) {
        (void)one_page(env, &spec, els, 6, 1, "page2");
    }
    heap_line("after", &in1, &ip1);
    ESP_LOGI(TAG, "heap_internal_free_before=%u after=%u psram_free_before=%u after=%u", in0, in1, ip0, ip1);
    heap_caps_free(els);
    ESP_LOGI(TAG, "M0 bench done");
}

#endif
