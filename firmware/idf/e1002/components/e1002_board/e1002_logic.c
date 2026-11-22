// 見 e1002_logic.h。
#include "e1002_logic.h"

#include <string.h>

static const struct {
    const char *name;
    uint8_t px;
} COLORS[] = {
    {"black", E1002_PX_BLACK}, {"white", E1002_PX_WHITE}, {"yellow", E1002_PX_YELLOW},
    {"red", E1002_PX_RED},     {"blue", E1002_PX_BLUE},   {"green", E1002_PX_GREEN},
};

uint8_t e1002_panel_index(const char *color_name)
{
    size_t i;

    if (color_name == NULL) {
        return E1002_PX_INVALID;
    }
    for (i = 0; i < sizeof(COLORS) / sizeof(COLORS[0]); ++i) {
        if (strcmp(color_name, COLORS[i].name) == 0) {
            return COLORS[i].px;
        }
    }
    return E1002_PX_INVALID;
}

unsigned e1002_build_map(const char *const *palette, unsigned count, uint8_t map[16])
{
    unsigned i, bad = 0;

    for (i = 0; i < 16u; ++i) {
        map[i] = E1002_PX_WHITE;
    }
    for (i = 0; i < count; ++i) {
        uint8_t px = i < 16u ? e1002_panel_index(palette[i]) : E1002_PX_INVALID;

        if (px == E1002_PX_INVALID) {
            ++bad;
        } else {
            map[i] = px;
        }
    }
    return bad;
}

size_t e1002_pack_pixels(const uint8_t *idx, size_t npx, const uint8_t map[16], uint8_t *out)
{
    size_t i, n = npx / 2u;

    for (i = 0; i < n; ++i) {
        uint8_t left = map[idx[2u * i] & 15u];
        uint8_t right = map[idx[2u * i + 1u] & 15u];

        out[i] = (uint8_t)((left << 4) | right);
    }
    return n;
}

int e1002_align_window(int x, int y, int w, int h, e1002_rect *out)
{
    int x0, x1, y0, y1;

    if (w <= 0 || h <= 0 || x >= E1002_PANEL_W || y >= E1002_PANEL_H || x + w <= 0 || y + h <= 0) {
        return -1;
    }
    x0 = x < 0 ? 0 : x;
    x1 = x + w > E1002_PANEL_W ? E1002_PANEL_W : x + w;
    y0 = y < 0 ? 0 : y;
    y1 = y + h > E1002_PANEL_H ? E1002_PANEL_H : y + h;
    x0 -= x0 % E1002_WINDOW_X_ALIGN;
    x1 = (x1 + E1002_WINDOW_X_ALIGN - 1) / E1002_WINDOW_X_ALIGN * E1002_WINDOW_X_ALIGN;    /* 面板寬 800 是 8 的倍數，不會超出 */
    out->x = x0;
    out->y = y0;
    out->w = x1 - x0;
    out->h = y1 - y0;
    return 0;
}

void e1002_window_params(const e1002_rect *r, uint8_t out[E1002_WINDOW_PARAM_BYTES])
{
    unsigned xe = (unsigned)(r->x + r->w - 1);
    unsigned ye = (unsigned)(r->y + r->h);          /* GxEPD2：controller issue (one more) */

    out[0] = (uint8_t)((unsigned)r->x >> 8); out[1] = (uint8_t)((unsigned)r->x & 0xFFu);
    out[2] = (uint8_t)(xe >> 8);             out[3] = (uint8_t)(xe & 0xFFu);
    out[4] = (uint8_t)((unsigned)r->y >> 8); out[5] = (uint8_t)((unsigned)r->y & 0xFFu);
    out[6] = (uint8_t)(ye >> 8);             out[7] = (uint8_t)(ye & 0xFFu);
    out[8] = 0x01;
}

size_t e1002_pack_window(const uint8_t *fb, int fb_w, const e1002_rect *r, const uint8_t map[16], size_t offset, uint8_t *out, size_t max)
{
    size_t row_bytes = (size_t)r->w / 2u, total = row_bytes * (size_t)r->h, i, n;

    if (offset >= total) {
        return 0;
    }
    n = total - offset < max ? total - offset : max;
    for (i = 0; i < n; ++i) {
        size_t pos = offset + i, row = pos / row_bytes, col = pos % row_bytes;
        const uint8_t *px = fb + (size_t)(r->y + (int)row) * (size_t)fb_w + (size_t)r->x + 2u * col;

        out[i] = (uint8_t)((map[px[0] & 15u] << 4) | map[px[1] & 15u]);
    }
    return n;
}

uint8_t e1002_sht40_crc8(const uint8_t *data, size_t n)
{
    uint8_t crc = 0xFFu;
    size_t i;
    int bit;

    for (i = 0; i < n; ++i) {
        crc ^= data[i];
        for (bit = 0; bit < 8; ++bit) {
            crc = (crc & 0x80u) ? (uint8_t)((crc << 1) ^ 0x31u) : (uint8_t)(crc << 1);
        }
    }
    return crc;
}

int e1002_sht40_convert(const uint8_t raw[6], float *temp_c, float *rh_pct)
{
    uint16_t t, h;
    float rh;

    if (e1002_sht40_crc8(raw, 2) != raw[2] || e1002_sht40_crc8(raw + 3, 2) != raw[5]) {
        return -1;
    }
    t = (uint16_t)((raw[0] << 8) | raw[1]);
    h = (uint16_t)((raw[3] << 8) | raw[4]);
    *temp_c = -45.0f + 175.0f * (float)t / 65535.0f;
    rh = -6.0f + 125.0f * (float)h / 65535.0f;
    *rh_pct = rh < 0.0f ? 0.0f : (rh > 100.0f ? 100.0f : rh);
    return 0;
}

uint32_t e1002_vbat_mv(uint32_t pin_mv) { return pin_mv * 2u; }

uint8_t e1002_battery_percent(uint32_t mv)
{
    const uint32_t empty = 3300u, full = 4200u;

    if (mv <= empty) {
        return 0;
    }
    if (mv >= full) {
        return 100;
    }
    return (uint8_t)((mv - empty) * 100u / (full - empty));
}

void e1002_key_init(e1002_key *k) { memset(k, 0, sizeof(*k)); }

void e1002_key_prime_woken(e1002_key *k, uint32_t now_ms)
{
    k->stable = 1;
    k->cand = 1;
    k->cand_ms = now_ms;
    k->down_ms = now_ms;
    k->long_sent = 1;
    k->consumed = 1;
}

int e1002_key_step(e1002_key *k, int pressed, uint32_t now_ms, uint8_t out[3])
{
    int n = 0;
    uint8_t p = pressed ? 1u : 0u;

    if (p != k->cand) {
        k->cand = p;
        k->cand_ms = now_ms;
    } else if (k->cand != k->stable && (uint32_t)(now_ms - k->cand_ms) >= E1002_KEY_DEBOUNCE_MS) {
        k->stable = k->cand;
        if (k->stable) {
            k->down_ms = now_ms;
            k->long_sent = 0;
            k->consumed = 0;
            out[n++] = E1002_KEY_DOWN;
        } else {
            if (!k->consumed) {
                out[n++] = E1002_KEY_UP;
                if (!k->long_sent) {
                    out[n++] = E1002_KEY_CLICK;
                }
            }
            k->consumed = 0;
        }
    }
    if (k->stable && !k->long_sent && (uint32_t)(now_ms - k->down_ms) >= E1002_KEY_LONG_MS) {
        k->long_sent = 1;
        out[n++] = E1002_KEY_LONG;
    }
    return n;
}
