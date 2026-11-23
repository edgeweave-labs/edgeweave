/* 開機測試圖的離線中文：見 font_card.h。除了記錄用的 ESP_LOGI，沒有平台相依（主機上用 tests/test_ew_font.py 編來測）。 */
#include "font_card.h"

#include <stdint.h>
#include <string.h>

#include "ew_font.h"
#include "ew_fonts.h"
#include "weave_contract.h" /* WEAVE_ELEM_MASK、WEAVE_HAS_* */

#ifdef ESP_PLATFORM
#include "esp_heap_caps.h"
#include "esp_log.h"
static const char *TAG = "font_card";
#endif

/* 16 px 一行最寬 480、28 px 一行、96 px「12:34」：緩衝大小用最壞情況（寬 × 行高）；放不下就回 TOO_LARGE、略過那一行。 */
#define BUF16 (60u * 24u)
#define BUF28 (60u * 40u)
#define BUF96 (40u * 150u)
static uint8_t s_b16[BUF16], s_b28[BUF28], s_b96[BUF96];

static unsigned add_line(weave_element *els, unsigned n, unsigned cap, const ew_font *f, const char *text, uint8_t *buf, size_t buf_cap, int W, int y)
{
    int w = 0, h = 0, missing = 0;
    if (f == NULL || n >= cap) {
        return n;
    }
    if (ew_text_render(f, text, strlen(text), W - 32, buf, buf_cap, &w, &h, &missing) != EW_FONT_OK || w <= 0 || h <= 0) {
        return n;
    }
    weave_element *e = &els[n];
    memset(e, 0, sizeof(*e));
    e->kind = WEAVE_ELEM_MASK;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e->x = (W - w) / 2;
    e->y = y;
    e->w = w;
    e->h = h;
    e->color = "black";
    e->bits = buf;
    e->bits_len = (uint32_t)(((w + 7) / 8) * h);
#ifdef ESP_PLATFORM
    ESP_LOGI(TAG, "%dpx \"%s\" %dx%d missing=%d", (int)f->px, text, w, h, missing);
#endif
    return n + 1u;
}

unsigned font_card_add(weave_element *els, unsigned n, unsigned cap, int W, int H)
{
    const int y0 = H / 2 + 100;   /* 中間的「EdgeWeave」與「480x800」之下 */
    (void)ew_fonts_init();
    n = add_line(els, n, cap, ew_font_pick(ew_fonts_text(), 16), "中文離線顯示 16px", s_b16, sizeof(s_b16), W, y0);
    n = add_line(els, n, cap, ew_font_pick(ew_fonts_text(), 28), "EdgeWeave 系統", s_b28, sizeof(s_b28), W, y0 + 32);
    n = add_line(els, n, cap, ew_fonts_digits(), "12:34", s_b96, sizeof(s_b96), W, y0 + 80);
#ifdef ESP_PLATFORM
    ESP_LOGI(TAG, "internal_free=%u", (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
#endif
    return n;
}
