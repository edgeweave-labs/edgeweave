/* 關機畫面與低電量畫面：見 shutdown_screen.h。場景元素 → weave_render，全部暫存放呼叫者給的工作區，不配置 heap。
 *
 * 版面（直向 480×800，座標單位是像素）：
 *   上面：裝置名稱的黑底標籤（設計稿 Shutdown 的左上角；名稱由呼叫者給，預設 "PDA"，不是原廠品牌）。
 *   左側：一張圓角卡片（已關機、關機時間、關機時電量）、一張待辦卡片（骨架：沒有待辦就沒有）、「按住電源鍵開機」。
 *   右側四顆標籤（由上而下：側上、音量＋、音量－、電源）與底部三顆（左、中、右）：黑色圓角標籤＋白色圖示，旁邊（標籤上方）印目前的用途。
 * 標籤的位置取自計畫給的參考座標（原廠 bg_shutdown.png 與設計稿；要對準實體鍵，真機核對，SOURCE.md「還沒在真機驗過」）。 */
#include <stdio.h>
#include <string.h>

#include "shutdown_screen.h"
#include "weave_contract.h"

#define BLACK "black"
#define WHITE "white"

/* ---- 參考座標（計畫 T10）：右側四個標籤區（x≈384–480；y 範圍上緣與下緣）、底部三個（y≈730–800；這裡的標籤從 742 起，高 58，貼著螢幕下緣） */
#define TAG_X 384
#define TAG_W 96
#define TAG_H 72
static const int k_right_zone[4][2] = {{146, 216}, {296, 372}, {418, 494}, {560, 640}};
static const int k_right_key[4] = {EW_PKEY_SIDE, EW_PKEY_VOL_UP, EW_PKEY_VOL_DOWN, EW_SHUTDOWN_KEY_POWER};
#define BOT_Y 742
#define BOT_H 58
static const int k_bottom_x[3][2] = {{0, 84}, {200, 320}, {358, 480}};

/* ---- 繪圖工作區 */

typedef struct {
    const ew_shutdown_canvas *cv;
    ew_shutdown_stats *st;
    uint8_t *arena;
    size_t cap, used;
    weave_element *elems;
    unsigned n;
    unsigned missing;
    unsigned max_mask_w, max_mask_h;
    int err;
} ctx;

typedef enum { AL_LEFT, AL_CENTER, AL_RIGHT } align;

static void *take(ctx *c, size_t n)
{
    const size_t at = (c->used + 7u) & ~(size_t)7u;
    if (c->err != 0) {
        return NULL;
    }
    if (at > c->cap || n > c->cap - at) {
        c->err = EW_SHUTDOWN_E_WORK;
        return NULL;
    }
    c->used = at + n;
    return c->arena + at;
}

static weave_element *add_el(ctx *c)
{
    weave_element *e;
    if (c->err != 0) {
        return NULL;
    }
    if (c->n >= EW_SHUTDOWN_MAX_ELEMENTS) {
        c->err = EW_SHUTDOWN_E_WORK;
        return NULL;
    }
    e = &c->elems[c->n++];
    memset(e, 0, sizeof(*e));
    return e;
}

static void log_text(ctx *c, const char *s)
{
    size_t have, add;
    if (c->st == NULL) {
        return;
    }
    have = strlen(c->st->texts);
    add = strlen(s);
    if (have + add + 2u <= sizeof(c->st->texts)) {
        memcpy(c->st->texts + have, s, add);
        c->st->texts[have + add] = '\n';
        c->st->texts[have + add + 1u] = '\0';
    }
}

/* 矩形（filled＝實心；radius＞0＝圓角，上限 WEAVE_MAX_RADIUS）。回元素索引（失敗 -1），讓卡片的框之後補寫。 */
static int rect(ctx *c, int x, int y, int w, int h, const char *color, int radius)
{
    weave_element *e = add_el(c);
    if (e == NULL) {
        return -1;
    }
    e->kind = WEAVE_ELEM_RECT;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e->x = x;
    e->y = y;
    e->w = w;
    e->h = h;
    e->filled = 1;
    e->color = color;
    if (radius > 0) {
        e->has |= WEAVE_HAS_RADIUS;
        e->radius = radius;
    }
    return (int)(c->n - 1u);
}

static void set_rect(weave_element *e, int x, int y, int w, int h, const char *color, int radius)
{
    memset(e, 0, sizeof(*e));
    e->kind = WEAVE_ELEM_RECT;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H | (radius > 0 ? WEAVE_HAS_RADIUS : 0u);
    e->x = x;
    e->y = y;
    e->w = w;
    e->h = h;
    e->filled = 1;
    e->color = color;
    e->radius = radius;
}

/* 折線（點是筆畫的中心；畫筆是 stroke×stroke 的方塊、點是它的左上角，所以每個點往左上移 stroke/2）。xy＝x0,y0,x1,y1,…（npts 個點）。 */
static void poly(ctx *c, const int *xy, unsigned npts, int stroke, const char *color)
{
    weave_element *e;
    int32_t *pts;
    unsigned i;
    if (c->err != 0) {
        return;
    }
    pts = (int32_t *)take(c, (size_t)npts * 2u * sizeof(int32_t));
    e = pts != NULL ? add_el(c) : NULL;
    if (e == NULL) {
        return;
    }
    for (i = 0; i < npts * 2u; ++i) {
        pts[i] = xy[i] - stroke / 2;
    }
    e->kind = WEAVE_ELEM_POLYLINE;
    e->has = WEAVE_HAS_STROKE;
    e->stroke = stroke;
    e->color = color;
    e->points = pts;
    e->point_ints = npts * 2u;
}

static void line(ctx *c, int x0, int y0, int x1, int y1, int stroke, const char *color)
{
    const int xy[4] = {x0, y0, x1, y1};
    poly(c, xy, 2u, stroke, color);
}

/* 圓弧：每 15 度一個點，i0 到 i1（含，可以超過 24 表示繞過一圈）；角度 0 在右邊、順時針（y 往下）。整數運算，主機與裝置畫出一樣的點。 */
static const int16_t k_cos24[24] = {1024, 989, 887, 724, 512, 265, 0, -265, -512, -724, -887, -989, -1024, -989, -887, -724, -512, -265, 0, 265, 512, 724, 887, 989};

static int scale(int r, int v)
{
    const int p = r * v;
    return (p >= 0 ? p + 512 : p - 512) / 1024;
}

static void arc(ctx *c, int cx, int cy, int r, int i0, int i1, int stroke, const char *color)
{
    int xy[2 * 26];
    unsigned n = 0;
    int i;
    for (i = i0; i <= i1 && n < 26u; ++i, ++n) {
        xy[2 * n] = cx + scale(r, k_cos24[((i % 24) + 24) % 24]);
        xy[2 * n + 1] = cy + scale(r, k_cos24[(((i % 24) + 24) % 24 + 18) % 24]);   /* sin(θ)＝cos(θ－90°)＝cos(θ＋270°) */
    }
    poly(c, xy, n, stroke, color);
}

static void box_outline(ctx *c, int x, int y, int w, int h, int stroke, const char *color)
{
    const int xy[10] = {x, y, x + w, y, x + w, y + h, x, y + h, x, y};
    poly(c, xy, 5u, stroke, color);
}

/* 一段文字（遮罩）：ax 依 align 是左緣、中心或右緣；y 是上緣。回畫出的高度（沒畫或失敗回 0），*out_w 回寬。 */
static int text(ctx *c, const ew_font *f, const char *s, int ax, int y, align a, int max_w, const char *color, int *out_w)
{
    int w = 0, h = 0, miss = 0, rc;
    size_t at, room, bytes;
    uint8_t *bits;
    weave_element *e;

    if (out_w != NULL) {
        *out_w = 0;
    }
    if (c->err != 0 || s[0] == '\0') {
        return 0;
    }
    at = (c->used + 7u) & ~(size_t)7u;
    if (at >= c->cap) {
        c->err = EW_SHUTDOWN_E_WORK;
        return 0;
    }
    bits = c->arena + at;
    room = c->cap - at;
    rc = ew_text_render(f, s, strlen(s), max_w, bits, room, &w, &h, &miss);
    if (rc == EW_FONT_E_TOO_LARGE) {
        c->err = EW_SHUTDOWN_E_WORK;
        return 0;
    }
    if (rc != EW_FONT_OK) {
        c->err = EW_SHUTDOWN_E_FONT;
        return 0;
    }
    c->missing += (unsigned)miss;
    log_text(c, s);
    if (w <= 0 || h <= 0) {
        return 0;
    }
    bytes = (size_t)((w + 7) / 8) * (size_t)h;
    c->used = at + bytes;
    e = add_el(c);
    if (e == NULL) {
        return 0;
    }
    e->kind = WEAVE_ELEM_MASK;
    e->has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e->x = a == AL_LEFT ? ax : (a == AL_CENTER ? ax - w / 2 : ax - w);
    e->y = y;
    e->w = w;
    e->h = h;
    e->color = color;
    e->bits = bits;
    e->bits_len = (uint32_t)bytes;
    if ((unsigned)w > c->max_mask_w) {
        c->max_mask_w = (unsigned)w;
    }
    if ((unsigned)h > c->max_mask_h) {
        c->max_mask_h = (unsigned)h;
    }
    if (out_w != NULL) {
        *out_w = w;
    }
    return h;
}

static int measure_w(const ew_font *f, const char *s)
{
    ew_text_layout lay;
    memset(&lay, 0, sizeof(lay));
    if (ew_text_measure(f, s, strlen(s), 4096, &lay) != EW_FONT_OK) {
        return 0;
    }
    return lay.width;
}

/* ---- 實體鍵的用途（和按鍵路由同一份對照表） */

static const char *role_label(int role)
{
    switch (role) {
    case EW_ROLE_HOME: return "主畫面";
    case EW_ROLE_PREV: return "上一頁";
    case EW_ROLE_NEXT: return "下一頁";
    case EW_ROLE_VOL_UP: return "音量+";
    case EW_ROLE_VOL_DOWN: return "音量-";
    case EW_ROLE_SIDE: return "重新整理";
    default: return "未設定";
    }
}

static int key_role(const ew_keymap *km, int key)
{
    if (key == EW_PKEY_LEFT) {
        return EW_ROLE_HOME;                 /* 左鍵永遠屬於系統（和 ew_keyroute_init 一樣） */
    }
    return km->role[key];
}

const char *ew_shutdown_key_label(const ew_keymap *km, int key)
{
    if (key == EW_SHUTDOWN_KEY_POWER) {
        return "電源";
    }
    if (km == NULL || key < 0 || key >= EW_PKEY_COUNT) {
        return "";
    }
    if (key == EW_PKEY_SIDE && km->side_notify) {
        return "通知";                           /* 系統設定「側上鍵」選了打開通知 */
    }
    return role_label(key_role(km, key));
}

/* ---- 圖示（白色，畫在黑色標籤上，約 30×30） */

static void icon(ctx *c, int role, int power, int cx, int cy)
{
    if (power) {                              /* 電源：缺口朝上的圓弧＋一條直線 */
        arc(c, cx, cy + 2, 11, 21, 39, 3, WHITE);
        line(c, cx, cy - 13, cx, cy - 1, 3, WHITE);
        return;
    }
    switch (role) {
    case EW_ROLE_HOME: {                      /* 四個方格 */
        int i;
        for (i = 0; i < 4; ++i) {
            box_outline(c, cx - 13 + (i % 2) * 15, cy - 13 + (i / 2) * 15, 11, 11, 2, WHITE);
        }
        break;
    }
    case EW_ROLE_PREV: {
        const int xy[6] = {cx + 5, cy - 11, cx - 6, cy, cx + 5, cy + 11};
        poly(c, xy, 3u, 3, WHITE);
        break;
    }
    case EW_ROLE_NEXT: {
        const int xy[6] = {cx - 5, cy - 11, cx + 6, cy, cx - 5, cy + 11};
        poly(c, xy, 3u, 3, WHITE);
        break;
    }
    case EW_ROLE_SIDE:                        /* 重新整理：缺口在右上的圓弧＋箭頭 */
        arc(c, cx, cy, 11, 0, 18, 3, WHITE);
        line(c, cx, cy - 11, cx - 7, cy - 17, 3, WHITE);
        line(c, cx, cy - 11, cx - 7, cy - 5, 3, WHITE);
        break;
    case EW_ROLE_VOL_UP:
        line(c, cx - 10, cy, cx + 10, cy, 3, WHITE);
        line(c, cx, cy - 10, cx, cy + 10, 3, WHITE);
        break;
    case EW_ROLE_VOL_DOWN:
        line(c, cx - 10, cy, cx + 10, cy, 3, WHITE);
        break;
    default:
        line(c, cx - 6, cy, cx + 6, cy, 2, WHITE);
        break;
    }
}

/* ---- 卡片（2 px 黑框、白底、圓角 8）：先佔兩個元素的位置，內容畫完知道高度之後再補寫 */

typedef struct {
    int outer, inner;
} card;

static card card_begin(ctx *c)
{
    card k;
    k.outer = rect(c, 0, 0, 1, 1, BLACK, 0);
    k.inner = rect(c, 0, 0, 1, 1, WHITE, 0);
    return k;
}

static void card_end(ctx *c, card k, int x, int y, int w, int h)
{
    if (k.outer < 0 || k.inner < 0 || c->err != 0) {
        return;
    }
    set_rect(&c->elems[k.outer], x, y, w, h, BLACK, 8);
    set_rect(&c->elems[k.inner], x + 2, y + 2, w - 4, h - 4, WHITE, 6);
}

/* ---- 標籤：右側（圓角在左、右緣貼螢幕邊）與底部（上緣圓角、下緣貼螢幕邊）*/

static void right_tag(ctx *c, const ew_keymap *km, int slot)
{
    const int key = k_right_key[slot];
    const int cy = (k_right_zone[slot][0] + k_right_zone[slot][1]) / 2;
    const int top = cy - TAG_H / 2;
    const int role = key == EW_SHUTDOWN_KEY_POWER ? EW_ROLE_NONE : key_role(km, key);
    const int lh = (int)ew_font_line_height(c->cv->f16);

    rect(c, TAG_X, top, TAG_W, TAG_H, BLACK, 8);
    rect(c, TAG_X + TAG_W - 8, top, 8, TAG_H, BLACK, 0);      /* 右邊兩個角貼著螢幕邊，不要圓 */
    icon(c, role, key == EW_SHUTDOWN_KEY_POWER, TAG_X + 48, cy);
    (void)text(c, c->cv->f16, ew_shutdown_key_label(km, key), TAG_X - 8, cy - lh / 2, AL_RIGHT, 110, BLACK, NULL);
}

static void bottom_tag(ctx *c, const ew_keymap *km, int slot)
{
    const int x0 = k_bottom_x[slot][0], x1 = k_bottom_x[slot][1];
    const int key = slot;                                    /* 0 左、1 中、2 右（EW_PKEY_LEFT／MIDDLE／RIGHT） */
    const int lh = (int)ew_font_line_height(c->cv->f16);
    const int ly = BOT_Y - 6 - lh;

    rect(c, x0, BOT_Y, x1 - x0, BOT_H, BLACK, 8);
    rect(c, x0, BOT_Y + BOT_H - 8, x1 - x0, 8, BLACK, 0);      /* 下緣貼螢幕邊 */
    if (slot == 0) {
        rect(c, x0, BOT_Y, 8, BOT_H, BLACK, 0);              /* 左緣貼螢幕邊：只有右上角是圓的 */
    } else if (slot == 2) {
        rect(c, x1 - 8, BOT_Y, 8, BOT_H, BLACK, 0);          /* 右緣貼螢幕邊：只有左上角是圓的 */
    }
    icon(c, key_role(km, key), 0, (x0 + x1) / 2, BOT_Y + BOT_H / 2);
    if (slot == 0) {
        (void)text(c, c->cv->f16, ew_shutdown_key_label(km, key), 20, ly, AL_LEFT, 150, BLACK, NULL);
    } else if (slot == 1) {
        (void)text(c, c->cv->f16, ew_shutdown_key_label(km, key), (x0 + x1) / 2, ly, AL_CENTER, 150, BLACK, NULL);
    } else {
        (void)text(c, c->cv->f16, ew_shutdown_key_label(km, key), 480 - 20, ly, AL_RIGHT, 150, BLACK, NULL);
    }
}

/* ---- 收尾：場景 → framebuffer */

static int ctx_open(ctx *c, const ew_shutdown_canvas *cv, ew_shutdown_stats *st)
{
    uintptr_t base;
    size_t pad;

    memset(c, 0, sizeof(*c));
    if (st != NULL) {
        memset(st, 0, sizeof(*st));
    }
    c->cv = cv;
    c->st = st;
    if (cv == NULL || cv->spec == NULL || cv->work == NULL || cv->pixels == NULL ||
        cv->pixels_size < (size_t)cv->spec->width * (size_t)cv->spec->height) {
        return EW_SHUTDOWN_E_ARG;
    }
    if (cv->f16 == NULL || cv->f28 == NULL) {
        return EW_SHUTDOWN_E_FONT;
    }
    base = (uintptr_t)cv->work;
    pad = (size_t)((8u - (base & 7u)) & 7u);
    if (cv->work_cap <= pad) {
        return EW_SHUTDOWN_E_WORK;
    }
    c->arena = (uint8_t *)cv->work + pad;
    c->cap = cv->work_cap - pad;
    c->elems = (weave_element *)take(c, sizeof(weave_element) * EW_SHUTDOWN_MAX_ELEMENTS);
    return c->elems != NULL ? 0 : EW_SHUTDOWN_E_WORK;
}

static int ctx_finish(ctx *c)
{
    weave_scene sc;
    weave_status ws;

    if (c->st != NULL) {
        c->st->elements = c->n;
        c->st->missing = c->missing;
        c->st->max_mask_w = c->max_mask_w;
        c->st->max_mask_h = c->max_mask_h;
        c->st->work_used = (unsigned)c->used;
    }
    if (c->err != 0) {
        return c->err;
    }
    sc.background = WHITE;
    sc.elements = c->elems;
    sc.count = c->n;
    ws = weave_render(c->cv->spec, &sc, c->cv->pixels, c->cv->pixels_size);
    if (c->st != NULL) {
        c->st->weave_code = ws.code;
    }
    return ws.code == WEAVE_OK ? EW_SHUTDOWN_OK : EW_SHUTDOWN_E_SCENE;
}

/* ---- 關機畫面 */

int ew_shutdown_render(const ew_shutdown_canvas *cv, const ew_shutdown_info *in, ew_shutdown_stats *st)
{
    ctx cx;
    ctx *c = &cx;
    const ew_font *f16, *f28;
    const int low = in != NULL && in->reason == EW_SHUTDOWN_LOW_BATTERY;
    const int lh16 = cv != NULL && cv->f16 != NULL ? (int)ew_font_line_height(cv->f16) : 0;
    const int lh28 = cv != NULL && cv->f28 != NULL ? (int)ew_font_line_height(cv->f28) : 0;
    char buf[40];
    int rc, x, y, w, h, i, pw;
    const char *title;
    card k;

    rc = ctx_open(c, cv, st);
    if (rc != 0) {
        return rc;
    }
    if (in == NULL) {
        return EW_SHUTDOWN_E_ARG;
    }
    f16 = cv->f16;
    f28 = cv->f28;

    /* 上面的裝置名稱：黑底圓角標籤（沒給或太寬就用預設的 "PDA"） */
    title = in->title != NULL && in->title[0] != '\0' ? in->title : "PDA";
    pw = measure_w(f28, title);
    if (pw <= 0 || pw > 400) {
        title = "PDA";
        pw = measure_w(f28, title);
    }
    (void)rect(c, 28, 58, pw + 32, lh28 + 8, BLACK, 8);
    (void)text(c, f28, title, 28 + 16, 58 + 4, AL_LEFT, 440, WHITE, NULL);

    /* 左側卡片：已關機、時間、電量 */
    x = 28;
    y = 150;
    w = 250;
    k = card_begin(c);
    h = 16;
    h += text(c, f16, low ? "電量過低，已關機" : "已關機", x + 16, y + h, AL_LEFT, w - 32, BLACK, NULL);
    if (in->has_time && in->mon >= 1 && in->mon <= 12 && in->day >= 1 && in->day <= 31 && in->hour >= 0 && in->hour <= 23 && in->min >= 0 && in->min <= 59) {
        snprintf(buf, sizeof(buf), "%02d/%02d %02d:%02d", in->mon, in->day, in->hour, in->min);
        h += 6;
        h += text(c, f28, buf, x + 16, y + h, AL_LEFT, w - 32, BLACK, NULL);
    }
    if (in->battery_pct >= 0) {
        snprintf(buf, sizeof(buf), "關機時電量 %d%%", in->battery_pct > 100 ? 100 : in->battery_pct);
        h += 6;
        h += text(c, f16, buf, x + 16, y + h, AL_LEFT, w - 32, BLACK, NULL);
    }
    h += 16;
    card_end(c, k, x, y, w, h);
    y += h + 18;

    /* 待辦卡片（骨架：沒有待辦提供者就不印這一區） */
    if (in->todo_n > 0u) {
        k = card_begin(c);
        h = 16;
        h += text(c, f16, "關機前的待辦", x + 16, y + h, AL_LEFT, w - 32, BLACK, NULL);
        for (i = 0; i < (int)in->todo_n && i < EW_SHUTDOWN_MAX_TODOS; ++i) {
            const int ty = y + h + 8;
            const int th = text(c, f16, in->todos[i], x + 16 + 22, ty, AL_LEFT, w - 32 - 22, BLACK, NULL);
            box_outline(c, x + 16, ty + (lh16 - 12) / 2, 12, 12, 2, BLACK);
            h += 8 + (th > lh16 ? th : lh16);
        }
        h += 16;
        card_end(c, k, x, y, w, h);
        y += h + 18;
    }

    /* 開機說明 */
    (void)text(c, f16, low ? "請先充電，再按住電源鍵開機" : "按住電源鍵開機", x, y, AL_LEFT, w, BLACK, NULL);

    /* 右側四顆、底部三顆標籤 */
    for (i = 0; i < 4; ++i) {
        right_tag(c, &in->keymap, i);
    }
    for (i = 0; i < 3; ++i) {
        bottom_tag(c, &in->keymap, i);
    }
    return ctx_finish(c);
}

/* ---- 低電量提示（全螢幕） */

int ew_lowbatt_render(const ew_shutdown_canvas *cv, int battery_pct, ew_shutdown_stats *st)
{
    ctx cx;
    ctx *c = &cx;
    char buf[32];
    int rc, y;

    rc = ctx_open(c, cv, st);
    if (rc != 0) {
        return rc;
    }
    /* 電池圖示：粗框、正極的小突起、裡面只剩一小格 */
    box_outline(c, 160, 190, 160, 80, 6, BLACK);
    (void)rect(c, 324, 214, 14, 32, BLACK, 0);
    (void)rect(c, 174, 204, 26, 52, BLACK, 0);
    y = 330;
    y += text(c, cv->f28, "電量過低", 240, y, AL_CENTER, 440, BLACK, NULL) + 14;
    y += text(c, cv->f28, "即將關機，請充電", 240, y, AL_CENTER, 440, BLACK, NULL) + 20;
    if (battery_pct >= 0) {
        snprintf(buf, sizeof(buf), "目前電量 %d%%", battery_pct > 100 ? 100 : battery_pct);
        (void)text(c, cv->f16, buf, 240, y, AL_CENTER, 440, BLACK, NULL);
    }
    return ctx_finish(c);
}
