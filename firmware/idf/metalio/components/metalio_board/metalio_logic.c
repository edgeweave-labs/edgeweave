// Metalio E-Ink 4 板子層的純函式。沒有 ESP-IDF、不讀硬體、不配置 heap。出處見 metalio_logic.h 與 SOURCE.md。
#include "metalio_logic.h"

#include <string.h>

/* ---- 旋轉 */

void ml_rot_portrait_to_panel(const uint8_t *src, uint8_t *dst)
{
    int lx, ly;

    memset(dst, 0xFF, ML_PANEL_BYTES);                                  /* 原廠 BlitA2i1ToPanelFb：先整面刷白 */
    for (ly = 0; ly < ML_LOGIC_H; ly++) {
        for (lx = 0; lx < ML_LOGIC_W; lx++) {
            const int white = (src[ly * ML_LOGIC_STRIDE + (lx >> 3)] & (0x80u >> (lx & 7))) != 0;
            const int px = ly;                                          /* 面板 x＝邏輯 y */
            const int py = ML_PANEL_H - 1 - lx;                         /* 面板 y＝479－邏輯 x */
            uint8_t *b = &dst[py * (ML_PANEL_W / 8) + (px >> 3)];
            const uint8_t mask = (uint8_t)(0x80u >> (px & 7));
            if (white) {
                *b |= mask;
            } else {
                *b = (uint8_t)(*b & ~mask);
            }
        }
    }
}

void ml_idx_to_panel(const uint8_t *idx, const uint8_t map[16], uint8_t *dst)
{
    int lx, ly;

    memset(dst, 0xFF, ML_PANEL_BYTES);
    for (ly = 0; ly < ML_LOGIC_H; ly++) {
        const uint8_t *row = idx + (size_t)ly * ML_LOGIC_W;
        for (lx = 0; lx < ML_LOGIC_W; lx++) {
            const uint8_t v = row[lx];
            const int white = v < 16u ? (map[v] != 0u) : 0;             /* 超出 palette 範圍的值當黑（node_core 驗證過，不會發生） */
            const int px = ly;
            const int py = ML_PANEL_H - 1 - lx;
            uint8_t *b = &dst[py * (ML_PANEL_W / 8) + (px >> 3)];
            const uint8_t mask = (uint8_t)(0x80u >> (px & 7));
            if (white) {
                *b |= mask;
            } else {
                *b = (uint8_t)(*b & ~mask);
            }
        }
    }
}

unsigned ml_build_map(const char *const *palette, unsigned count, uint8_t map[16])
{
    unsigned i, bad = 0;

    memset(map, 0, 16);
    for (i = 0; i < count; i++) {
        if (i >= 16u) {
            bad++;
        } else if (palette[i] != NULL && strcmp(palette[i], "white") == 0) {
            map[i] = 1;
        } else if (palette[i] != NULL && strcmp(palette[i], "black") == 0) {
            map[i] = 0;
        } else {
            map[i] = 0;
            bad++;
        }
    }
    return bad;
}

/* ---- 觸控分類 */

int ml_touch_classify(int x, int y, int *out_x, int *out_y)
{
    int d_left, d_right, d_middle;

    if (x < 0 || x >= ML_LOGIC_W || y < 0 || y > ML_TOUCH_Y_MAX) {
        return ML_TOUCH_NONE;
    }
    if (y < ML_LOGIC_H) {
        if (out_x != NULL) {
            *out_x = x;
        }
        if (out_y != NULL) {
            *out_y = y;
        }
        return ML_TOUCH_SCREEN;
    }
    d_left = x > ML_VK_LEFT_X ? x - ML_VK_LEFT_X : ML_VK_LEFT_X - x;
    d_right = x > ML_VK_RIGHT_X ? x - ML_VK_RIGHT_X : ML_VK_RIGHT_X - x;
    d_middle = x > ML_VK_MIDDLE_X ? x - ML_VK_MIDDLE_X : ML_VK_MIDDLE_X - x;
    if (d_left <= d_right && d_left <= d_middle) {
        return ML_KEY_LEFT;
    }
    return d_right <= d_middle ? ML_KEY_RIGHT : ML_KEY_MIDDLE;
}

int ml_key_index_of(int cls)
{
    switch (cls) {
    case ML_KEY_LEFT:
        return ML_KEYIDX_LEFT;
    case ML_KEY_MIDDLE:
        return ML_KEYIDX_MIDDLE;
    case ML_KEY_RIGHT:
        return ML_KEYIDX_RIGHT;
    default:
        return -1;
    }
}

/* ---- 電量 */

int ml_bq27220_soc(uint16_t mv)
{
    if (mv >= ML_BATT_FULL_MV) {
        return 100;
    }
    if (mv <= ML_BATT_EMPTY_MV) {
        return 0;
    }
    return (int)(((uint32_t)(mv - ML_BATT_EMPTY_MV) * 100u + (ML_BATT_FULL_MV - ML_BATT_EMPTY_MV) / 2u) / (ML_BATT_FULL_MV - ML_BATT_EMPTY_MV));
}

/* ---- SSD1677 */

static const ml_epd_step kInit[] = {
    {ML_EPD_CMD_SWRST, 0, {0}, 10},
    {ML_EPD_CMD_TEMP_SENSOR, 1, {0x80}, 0},
    {ML_EPD_CMD_PING_PONG, 10, {0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00}, 0},
    {ML_EPD_CMD_BOOSTER, 5, {0xAE, 0xC7, 0xC3, 0xC0, 0x80}, 0},
    {ML_EPD_CMD_DRIVER_OUTPUT, 3, {(uint8_t)((ML_PANEL_H - 1) & 0xFF), (uint8_t)((ML_PANEL_H - 1) >> 8), 0x02}, 0},
    {ML_EPD_CMD_BORDER, 1, {ML_EPD_BORDER_FULL}, 0},
};

int ml_epd_init_step(unsigned i, ml_epd_step *out)
{
    if (i >= sizeof(kInit) / sizeof(kInit[0])) {
        return -1;
    }
    *out = kInit[i];
    return 0;
}

void ml_epd_ram_area(unsigned x, unsigned y, unsigned w, unsigned h, uint8_t ramx[4], uint8_t ramy[4], uint8_t xc[2], uint8_t yc[2])
{
    const unsigned yrev = ML_PANEL_H - y - h;
    const unsigned xe = x + w - 1u;
    const unsigned ys = yrev + h - 1u;

    ramx[0] = (uint8_t)(x & 0xFF);
    ramx[1] = (uint8_t)(x >> 8);
    ramx[2] = (uint8_t)(xe & 0xFF);
    ramx[3] = (uint8_t)(xe >> 8);
    ramy[0] = (uint8_t)(ys & 0xFF);
    ramy[1] = (uint8_t)(ys >> 8);
    ramy[2] = (uint8_t)(yrev & 0xFF);
    ramy[3] = (uint8_t)(yrev >> 8);
    xc[0] = (uint8_t)(x & 0xFF);
    xc[1] = (uint8_t)(x >> 8);
    yc[0] = (uint8_t)(ys & 0xFF);
    yc[1] = (uint8_t)(ys >> 8);
}

void ml_epd_lut_regs_of(const uint8_t lut[ML_EPD_LUT_BYTES], ml_epd_lut_regs *out)
{
    out->vcom = lut[109];
    out->gate = lut[105];
    out->source[0] = lut[106];
    out->source[1] = lut[107];
    out->source[2] = lut[108];
}

uint8_t ml_epd_ctrl2(int mode, int opt_path)
{
    switch (mode) {
    case ML_RM_FULL:
    case ML_RM_STANDBY:
        return opt_path ? ML_EPD_CTRL2_FULL_OPT : ML_EPD_CTRL2_FULL;
    case ML_RM_PARTIAL:
        return opt_path ? ML_EPD_CTRL2_PARTIAL_OPT : ML_EPD_CTRL2_PARTIAL;
    case ML_RM_FULL_FAST:
        return ML_EPD_CTRL2_FULL_FAST;
    case ML_RM_GRAY:
        return ML_EPD_CTRL2_GRAY;
    default:
        return 0;
    }
}

int ml_epd_lut_of_mode(int mode)
{
    switch (mode) {
    case ML_RM_GRAY:
        return ML_LUT_GRAY;
    case ML_RM_PARTIAL:
        return ML_LUT_PARTIAL;
    default:
        return ML_LUT_FAST;
    }
}

int ml_epd_lut_after(int mode)
{
    return mode == ML_RM_FULL_FAST ? ML_LUT_NONE : ml_epd_lut_of_mode(mode);
}

int ml_epd_post_full(int mode, int opt_path)
{
    return !opt_path && mode != ML_RM_PARTIAL;
}

int ml_epd_analog_left_on(uint8_t ctrl2) { return (ctrl2 & 0x03u) == 0u; }

int ml_epd_is_gray(int mode) { return mode == ML_RM_GRAY; }

int ml_epd_pick_mode(int want_partial, int want_fast, int want_standby, int panel_known, int last_failed)
{
    const int trusted = panel_known && !last_failed;

    if (want_partial && trusted) {
        return ML_RM_PARTIAL;
    }
    if (want_standby) {
        return ML_RM_STANDBY;
    }
    if (want_fast && trusted) {
        return ML_RM_FULL_FAST;
    }
    return ML_RM_FULL;
}

/* ---- 局部視窗 */

int ml_region_from_scene(int sx, int sy, int sw, int sh, ml_rect *out)
{
    int x1, y1, px0, px1;

    if (sw <= 0 || sh <= 0) {
        return -1;
    }
    x1 = sx + sw;
    y1 = sy + sh;
    if (sx < 0) {
        sx = 0;
    }
    if (sy < 0) {
        sy = 0;
    }
    if (x1 > ML_LOGIC_W) {
        x1 = ML_LOGIC_W;
    }
    if (y1 > ML_LOGIC_H) {
        y1 = ML_LOGIC_H;
    }
    if (sx >= x1 || sy >= y1) {
        return -1;
    }
    px0 = sy & ~7;                                  /* 面板 x＝場景 y，往下對齊 8 */
    px1 = (y1 + 7) & ~7;                            /* 往上對齊 8（800 是 8 的倍數，不會超出） */
    out->x = px0;
    out->w = px1 - px0;
    out->y = ML_PANEL_H - x1;                       /* 面板 y＝479－場景 x：場景 x 範圍 [sx, x1) 轉成 [480-x1, 480-sx) */
    out->h = x1 - sx;
    return 0;
}

unsigned ml_region_bytes(const ml_rect *r) { return (unsigned)(r->w / 8) * (unsigned)r->h; }

int ml_region_is_whole(const ml_rect *r) { return r->x == 0 && r->y == 0 && r->w == ML_PANEL_W && r->h == ML_PANEL_H; }

void ml_idx_to_panel_region(const uint8_t *idx, const uint8_t map[16], const ml_rect *r, uint8_t *frame)
{
    const int lx0 = ML_PANEL_H - r->y - r->h;       /* 這一塊對應的場景 x 範圍 [lx0, lx0+h) */
    int ly, lx;

    for (ly = r->x; ly < r->x + r->w; ly++) {       /* 場景列優先讀（連續），面板位元組寫在內部 RAM 的緩衝裡，和 ml_idx_to_panel 同一個迴圈方向 */
        const uint8_t *row = idx + (size_t)ly * ML_LOGIC_W;

        for (lx = lx0; lx < lx0 + r->h; lx++) {
            const uint8_t v = row[lx];
            const int white = v < 16u ? (map[v] != 0u) : 0;
            const int py = ML_PANEL_H - 1 - lx;
            uint8_t *b = &frame[py * (ML_PANEL_W / 8) + (ly >> 3)];
            const uint8_t mask = (uint8_t)(0x80u >> (ly & 7));

            if (white) {
                *b |= mask;
            } else {
                *b = (uint8_t)(*b & ~mask);
            }
        }
    }
}

void ml_region_gather(const uint8_t *frame, const ml_rect *r, uint8_t *out)
{
    const int bytes = r->w / 8;
    int i;

    for (i = 0; i < r->h; i++) {
        memcpy(out + (size_t)i * (size_t)bytes, frame + (size_t)(r->y + i) * (ML_PANEL_W / 8) + (size_t)(r->x / 8), (size_t)bytes);
    }
}

/* ---- 按鍵 */

void ml_key_init(ml_key *k) { memset(k, 0, sizeof(*k)); }

int ml_key_step(ml_key *k, int pressed, uint32_t now_ms, uint8_t out[3])
{
    return ml_key_step_ex(k, pressed, now_ms, ML_KEY_LONG_MS, out);
}

int ml_key_step_ex(ml_key *k, int pressed, uint32_t now_ms, uint32_t long_ms, uint8_t out[3])
{
    int n = 0;
    const uint8_t p = pressed ? 1u : 0u;

    if (p != k->cand) {
        k->cand = p;
        k->cand_ms = now_ms;
    } else if (k->cand != k->stable && (uint32_t)(now_ms - k->cand_ms) >= ML_KEY_DEBOUNCE_MS) {
        k->stable = k->cand;
        if (k->stable) {
            k->down_ms = now_ms;
            k->long_sent = 0;
            out[n++] = ML_KEY_EV_DOWN;
        } else {
            out[n++] = ML_KEY_EV_UP;
            if (!k->long_sent) {
                out[n++] = ML_KEY_EV_CLICK;
            }
        }
    }
    if (k->stable && !k->long_sent && (uint32_t)(now_ms - k->down_ms) >= long_ms) {
        k->long_sent = 1;
        out[n++] = ML_KEY_EV_LONG;
    }
    return n;
}

/* ---- 電源鍵 */

void ml_pwrkey_init(ml_pwrkey *p, int held_at_boot)
{
    memset(p, 0, sizeof(*p));
    p->suppress = held_at_boot ? 1u : 0u;
}

void ml_pwrkey_wake(ml_pwrkey *p, int held_now)
{
    p->swallow = held_now ? 1u : 0u;
}

int ml_pwrkey_step(ml_pwrkey *p, int pressed, uint32_t now_ms, uint8_t out[3])
{
    uint8_t raw[3];
    const int n = ml_key_step_ex(&p->k, pressed, now_ms, ML_PWR_LONG_MS, raw);
    int i, m = 0, saw_up = 0;

    for (i = 0; i < n; ++i) {
        if (raw[i] == ML_KEY_EV_UP) {
            saw_up = 1;
        }
    }
    if (p->suppress) {
        if (saw_up) {
            p->suppress = 0;     /* 放開了：從下一次按壓開始認；這一批（含放開帶來的 click）全吞掉 */
        }
        return 0;
    }
    for (i = 0; i < n; ++i) {
        if (p->swallow && raw[i] == ML_KEY_EV_CLICK) {
            continue;
        }
        out[m++] = raw[i];
    }
    if (p->swallow && (saw_up || (!pressed && !p->k.stable))) {
        p->swallow = 0;          /* 叫醒的那次按壓結束（或還沒過去彈跳就放開了）：之後的 click 照常 */
    }
    return m;
}

/* ---- PCF8563 */

static int bcd_ok(uint8_t v) { return (v & 0x0Fu) <= 9u && (v >> 4) <= 9u; }
static int bcd2(uint8_t v) { return (int)(v >> 4) * 10 + (int)(v & 0x0Fu); }
static uint8_t to_bcd(int v) { return (uint8_t)(((v / 10) << 4) | (v % 10)); }

int ml_pcf8563_decode(const uint8_t raw[7], ml_datetime *out)
{
    const uint8_t b[7] = {(uint8_t)(raw[0] & 0x7Fu), (uint8_t)(raw[1] & 0x7Fu), (uint8_t)(raw[2] & 0x3Fu), (uint8_t)(raw[3] & 0x3Fu),
                          (uint8_t)(raw[4] & 0x07u), (uint8_t)(raw[5] & 0x1Fu), raw[6]};
    unsigned i;

    for (i = 0; i < 7; ++i) {
        if (!bcd_ok(b[i])) {
            return -1;
        }
    }
    out->sec = bcd2(b[0]);
    out->min = bcd2(b[1]);
    out->hour = bcd2(b[2]);
    out->day = bcd2(b[3]);
    out->wday = b[4];
    out->mon = bcd2(b[5]);
    out->year = 2000 + bcd2(b[6]);
    if (out->sec > 59 || out->min > 59 || out->hour > 23 || out->day < 1 || out->day > 31 || out->mon < 1 || out->mon > 12 || out->wday > 6) {
        return -1;
    }
    return (raw[0] & 0x80u) ? 1 : 0;
}

int ml_pcf8563_encode(const ml_datetime *in, uint8_t raw[7])
{
    if (in->year < 2000 || in->year > 2099 || in->mon < 1 || in->mon > 12 || in->day < 1 || in->day > 31 || in->hour < 0 || in->hour > 23 ||
        in->min < 0 || in->min > 59 || in->sec < 0 || in->sec > 59) {
        return -1;
    }
    raw[0] = to_bcd(in->sec);
    raw[1] = to_bcd(in->min);
    raw[2] = to_bcd(in->hour);
    raw[3] = to_bcd(in->day);
    raw[4] = to_bcd(((in->wday % 7) + 7) % 7);
    raw[5] = to_bcd(in->mon);
    raw[6] = to_bcd(in->year - 2000);
    return 0;
}

/* ---- I2C 逾時重試、light sleep 喚醒來源 */

int ml_i2c_should_retry(int is_timeout, unsigned attempts_done)
{
    return is_timeout && attempts_done <= ML_I2C_RETRY_MAX;
}

int ml_ls_plan(uint32_t want, uint32_t low_now, uint32_t *enable, uint32_t *stuck)
{
    const uint32_t keys = ML_WAKE_POWER | ML_WAKE_SIDE;
    *enable = 0;
    *stuck = 0;
    if (want & low_now & keys) {
        return 1;
    }
    *stuck = want & low_now & (ML_WAKE_TOUCH | ML_WAKE_EXP);
    *enable = want & ~low_now;
    return 0;
}

int ml_wake_is_key(uint32_t by)
{
    return (by & (ML_WAKE_POWER | ML_WAKE_EXP | ML_WAKE_SIDE)) != 0;
}

/* ---- USB 有沒有接 */

const uint32_t ml_usb_hold_ms = ML_USB_HOLD_MS;

void ml_usb_init(ml_usb *s) { memset(s, 0, sizeof(*s)); }

int ml_usb_step(ml_usb *s, uint32_t now_ms, int vbus_stat, int chg_stat, int host_connected)
{
    if (vbus_stat > 0 || chg_stat > 0 || host_connected) {
        s->seen = 1;
        s->last_ms = now_ms;
        return 1;
    }
    return s->seen && (uint32_t)(now_ms - s->last_ms) < ML_USB_HOLD_MS;
}

/* ---- 觸控事件流 */

void ml_ts_init(ml_ts *s) { memset(s, 0, sizeof(*s)); }

static int d2(int ax, int ay, int bx, int by) { return (ax - bx) * (ax - bx) + (ay - by) * (ay - by); }

static int ts_out(ml_ts_event *o, int kind, int x, int y)
{
    o->kind = kind;
    o->x = x;
    o->y = y;
    return 1;
}

int ml_ts_step(ml_ts *s, int contact, int x, int y, uint32_t now_ms, ml_ts_event *out)
{
    if (s->tap_pending) {
        s->tap_pending = 0;
        return ts_out(out, ML_TS_TAP, s->tap_x, s->tap_y);
    }
    if (contact) {
        s->x = x;
        s->y = y;
        if (!s->active) {
            s->active = 1;
            s->down_x = s->sent_x = x;
            s->down_y = s->sent_y = y;
            s->down_ms = s->sent_ms = s->last_contact_ms = now_ms;
            s->max_d2 = 0;
            return ts_out(out, ML_TS_DOWN, x, y);
        }
        {
            const int dd = d2(x, y, s->down_x, s->down_y);
            s->last_contact_ms = now_ms;
            if (dd > s->max_d2) {
                s->max_d2 = dd;
            }
            if ((uint32_t)(now_ms - s->sent_ms) >= ML_TS_MOVE_MIN_MS && d2(x, y, s->sent_x, s->sent_y) >= ML_TS_MOVE_MIN_PX * ML_TS_MOVE_MIN_PX) {
                s->sent_x = x;
                s->sent_y = y;
                s->sent_ms = now_ms;
                return ts_out(out, ML_TS_MOVE, x, y);
            }
        }
        return 0;
    }
    if (s->active && (uint32_t)(now_ms - s->last_contact_ms) >= ML_TS_RELEASE_MS) {
        s->active = 0;
        if (s->max_d2 < ML_TS_TAP_MAX_PX * ML_TS_TAP_MAX_PX && (uint32_t)(s->last_contact_ms - s->down_ms) < ML_TS_TAP_MAX_MS) {
            s->tap_pending = 1;
            s->tap_x = s->down_x;
            s->tap_y = s->down_y;
        }
        return ts_out(out, ML_TS_UP, s->x, s->y);
    }
    return 0;
}

/* ---- 再充 kick 的判斷（偏差 45）---- */
void ml_recharge_init(ml_recharge *s) {
    s->fails = 0;
    s->backoff = 0;
    s->resume_ms = 0;
}

static int recharge_waiting(const ml_recharge *s, uint32_t now_ms) {
    return s->backoff && (int32_t)(now_ms - s->resume_ms) < 0;
}

int ml_recharge_step(ml_recharge *s, int vbus_present, unsigned stat, int ma, int vbat_below, uint32_t now_ms) {
    if (!vbus_present || stat != 0) {
        ml_recharge_init(s);          /* 沒有輸入，或已經在充：重新計數 */
        return 0;
    }
    if (s->backoff) {
        if (recharge_waiting(s, now_ms)) {
            return 0;
        }
        s->backoff = 0;              /* 等夠了：再給 ML_RECHARGE_MAX_TRIES 次機會 */
        s->fails = 0;
    }
    if (ma >= ML_RECHARGE_CURRENT_MAX_MA || !vbat_below) {
        return 0;
    }
    s->fails++;
    if (s->fails >= ML_RECHARGE_MAX_TRIES) {
        s->backoff = 1;
        s->resume_ms = now_ms + ML_RECHARGE_BACKOFF_MS;
    }
    return 1;
}

uint32_t ml_recharge_next_ms(const ml_recharge *s, int vbus_present, unsigned stat, int vbat_below, uint32_t now_ms) {
    if (vbus_present && stat == 0 && vbat_below && !recharge_waiting(s, now_ms)) {
        return ML_RECHARGE_FAST_MS;
    }
    return ML_RECHARGE_IDLE_MS;
}
