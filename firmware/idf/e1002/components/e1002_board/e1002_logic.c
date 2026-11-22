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
