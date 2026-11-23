/* factory 救援映像的畫面（見 rescue_main.h）。「救援模式」四個字是預先點陣化的（rescue_glyphs.h，tools/rescue_glyphs.py 產生），
 * 其餘是場景渲染器內建的 ASCII 字級；救援映像不帶整份字型。 */
#include "rescue_main.h"

#include <stdio.h>
#include <string.h>

#include "rescue_glyphs.h"
#include "weave_contract.h"

#define MEDIUM_CELL_W 14 /* 場景渲染器 medium 字級的格寬（scene/weave_scene.c TIERS） */
#define LARGE_CELL_W 28
#define SMALL_CELL_W 7
#define MAX_ELEMENTS 12
#define LINE_MAX 48

static const char *const kWantedCaps[] = {"screen", "sleep", "fw", "log"};

int rescue_cap_wanted(const char *id)
{
    size_t i;

    for (i = 0; i < sizeof(kWantedCaps) / sizeof(kWantedCaps[0]); ++i) {
        if (strcmp(id, kWantedCaps[i]) == 0) {
            return 1;
        }
    }
    return 0;
}

static weave_element g_els[MAX_ELEMENTS];
static char g_lines[3][LINE_MAX];

static weave_element *next_el(unsigned *n)
{
    weave_element *e = &g_els[(*n)++];

    memset(e, 0, sizeof(*e));
    e->color = "black";
    return e;
}

static void put_text(unsigned *n, int x, int y, const char *text, const char *tier)
{
    weave_element *e = next_el(n);

    e->kind = WEAVE_ELEM_TEXT;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y;
    e->x = x;
    e->y = y;
    e->text = text;
    e->text_len = (uint32_t)strlen(text);
    e->tier = tier;
}

/* "標籤: 值"，整行不超過 max_chars 個字（值被截短）；只放 ASCII，其他位元組換成 '?'（場景渲染器的內建字級只有 ASCII）。 */
static void fit_line(char *dst, const char *label, const char *value, int max_chars)
{
    size_t room, used, i;

    snprintf(dst, LINE_MAX, "%s", label);
    used = strlen(dst);
    room = (size_t)max_chars > used ? (size_t)max_chars - used : 0u;
    for (i = 0; value != NULL && value[i] != '\0' && i < room && used + i + 1u < LINE_MAX; ++i) {
        dst[used + i] = (value[i] >= 0x20 && value[i] < 0x7F) ? value[i] : '?';
    }
    dst[used + i] = '\0';
}

int rescue_render(const weave_spec *spec, uint8_t *fb, size_t fb_len, const char *version, const char *node, const char *ip)
{
    static const char *const kTitle = "RESCUE";
    static const char *const kHint1 = "Waiting for the Hub to push firmware.";
    static const char *const kHint2 = "This screen goes away after the update.";
    unsigned n = 0;
    const int w = spec->width;
    const int cols = w / MEDIUM_CELL_W;
    weave_element *e;
    weave_scene sc;
    weave_status st;

    e = next_el(&n);                         /* 「救援模式」遮罩，水平置中 */
    e->kind = WEAVE_ELEM_MASK;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e->x = (w - RESCUE_TITLE_W) / 2;
    e->y = 110;
    e->w = RESCUE_TITLE_W;
    e->h = RESCUE_TITLE_H;
    e->bits = rescue_title_bits;
    e->bits_len = sizeof(rescue_title_bits);
    put_text(&n, (w - (int)strlen(kTitle) * LARGE_CELL_W) / 2, 236, kTitle, "large");
    e = next_el(&n);                         /* 分隔線 */
    e->kind = WEAVE_ELEM_RECT;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e->filled = 1;
    e->x = 48;
    e->y = 316;
    e->w = w - 96;
    e->h = 4;
    fit_line(g_lines[0], "Version: ", version != NULL ? version : "unknown", cols - 2);
    fit_line(g_lines[1], "Node:    ", node != NULL ? node : "unknown", cols - 2);
    fit_line(g_lines[2], "IP:      ", ip != NULL ? ip : "(waiting for Wi-Fi)", cols - 2);
    put_text(&n, 24, 356, g_lines[0], "medium");
    put_text(&n, 24, 396, g_lines[1], "medium");
    put_text(&n, 24, 436, g_lines[2], "medium");
    put_text(&n, (w - (int)strlen(kHint1) * SMALL_CELL_W) / 2, 540, kHint1, "small");
    put_text(&n, (w - (int)strlen(kHint2) * SMALL_CELL_W) / 2, 560, kHint2, "small");

    sc.background = "white";
    sc.elements = g_els;
    sc.count = n;
    st = weave_render(spec, &sc, fb, fb_len);
    return (int)st.code;
}
