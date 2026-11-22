// reTerminal E1002 板子層的純函式：沒有 ESP-IDF、不讀硬體，主機上編成 .so 給 tests/test_e1002_board.py 驗。
// 驅動只負責把這裡算好的東西送到腳位上。出處見 SOURCE.md。
#ifndef E1002_LOGIC_H
#define E1002_LOGIC_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- 面板色索引（ED2208-GCA，Zephyr color-palette：0 黑、1 白、2 黃、3 紅、4 保留不能用、5 藍、6 綠） */
#define E1002_PX_BLACK 0u
#define E1002_PX_WHITE 1u
#define E1002_PX_YELLOW 2u
#define E1002_PX_RED 3u
#define E1002_PX_RESERVED 4u
#define E1002_PX_BLUE 5u
#define E1002_PX_GREEN 6u
#define E1002_PX_INVALID 0xFFu

/* 色名（contract/capabilities.toml 的 [colors]）→ 面板色索引；不認得回 E1002_PX_INVALID。 */
uint8_t e1002_panel_index(const char *color_name);

/* palette（色名陣列，索引就是 framebuffer 的值）→ 對照表 map[16]。不認得的名字（或 count 超過 16）填白色並計數，
 * 回傳不認得的個數（0＝全部認得）；呼叫端要把它當錯誤記下來，不能默默顯示成白色。 */
unsigned e1002_build_map(const char *const *palette, unsigned count, uint8_t map[16]);

/* framebuffer（每像素 1 byte，palette 索引）→ 面板的 4 bit 色碼：一個 byte 兩個像素，高 nibble 在左
 * （Seeed_GFX EPD_PUSH_NEW_COLORS：先取 b>>4 當左邊那顆；Zephyr display_ed2208_gca.c PIXEL_FORMAT_I_4 同）。
 * npx 要是偶數；回傳寫出的 byte 數（npx/2）。 */
size_t e1002_pack_pixels(const uint8_t *idx, size_t npx, const uint8_t map[16], uint8_t *out);

/* ---- 局部刷新視窗（0x83）。出處與沒查到的事見 SOURCE.md「局部刷新」：指令與參數的排法照 GxEPD2（Seeed_GFX 對 ED2208 沒有視窗指令、Zephyr 明寫不支援）。 */
#define E1002_PANEL_W 800
#define E1002_PANEL_H 480
#define E1002_WINDOW_X_ALIGN 8     /* x 起點往下、右緣往上對齊到 8 像素（4 bit 一像素＝一個 byte 兩像素，至少要 2；Seeed_GFX EPaper::update 說 x、y 取 8 的倍數，取較嚴的） */
#define E1002_WINDOW_PARAM_BYTES 9 /* 0x83 後面跟 9 個 byte：x 起訖（各 2）、y 起訖（各 2）、0x01 */

typedef struct {
    int x, y, w, h;
} e1002_rect;

/* 核心給的外框（沒對齊）→ 要驅動的視窗：x 起點取 8 的倍數往左、右緣取 8 的倍數往右（所以寬度一定是 8 的倍數、packed 後每列整數個 byte），y 照原樣，夾在面板內。
 * 外框是空的或完全在面板外回 -1（不動 out）；否則 0。 */
int e1002_align_window(int x, int y, int w, int h, e1002_rect *out);

/* 0x83 的 9 個參數（GxEPD2 _setPartialRamArea）：xs＝x、xe＝x+w-1、ys＝y、ye＝y+h（控制器的怪癖：y 的終點多 1）、最後 0x01；位址都是高 byte 在前。 */
void e1002_window_params(const e1002_rect *r, uint8_t out[E1002_WINDOW_PARAM_BYTES]);

/* 視窗內容的 packed 資料流（DTM 0x10 後面送的）：視窗每列 w/2 個 byte、共 h 列，由上往下；每個 byte 左像素在高 nibble（同 e1002_pack_pixels）。
 * fb 是整張畫面（每像素 1 byte，寬 fb_w）；寫出資料流從 offset 起最多 max 個 byte，回傳寫了幾個（到結尾為止）。r 要是 e1002_align_window 的結果。 */
size_t e1002_pack_window(const uint8_t *fb, int fb_w, const e1002_rect *r, const uint8_t map[16], size_t offset, uint8_t *out, size_t max);

/* ---- SHT40（I2C 0x44，命令 0xFD＝高精度）：6 bytes＝溫度 2＋CRC＋濕度 2＋CRC */
uint8_t e1002_sht40_crc8(const uint8_t *data, size_t n);                       /* 多項式 0x31、初值 0xFF */
int e1002_sht40_convert(const uint8_t raw[6], float *temp_c, float *rh_pct);   /* 0 成功；CRC 不對回 -1 且不動輸出 */

/* ---- 電池：VBAT 經 10K／10K 分壓（÷2）進 GPIO1 */
uint32_t e1002_vbat_mv(uint32_t pin_mv);
uint8_t e1002_battery_percent(uint32_t mv);   /* 3300–4200 mV 的直線；沒有拿真電池校準過 */

/* ---- 按鍵（低電位＝按下）：去彈跳 30 ms；按住 800 ms 發一次 long；放開發 up，沒發過 long 就再發 click */
#define E1002_KEY_DEBOUNCE_MS 30u
#define E1002_KEY_LONG_MS 800u
enum { E1002_KEY_NONE = 0, E1002_KEY_DOWN = 1, E1002_KEY_UP = 2, E1002_KEY_CLICK = 3, E1002_KEY_LONG = 4 };

typedef struct {
    uint8_t stable;      /* 去彈跳後的狀態：1＝按著 */
    uint8_t cand;        /* 正在觀察的新狀態 */
    uint8_t long_sent;
    uint8_t consumed;    /* 1＝這一次按壓已經被別人報過了（例如喚醒），放開時不再發 up／click */
    uint32_t cand_ms;
    uint32_t down_ms;
} e1002_key;

void e1002_key_init(e1002_key *k);
/* 這顆鍵一開機就按著，而且是它把板子叫醒的（喚醒事件已經由核心補發）：放開時不要重複報。 */
void e1002_key_prime_woken(e1002_key *k, uint32_t now_ms);
/* 餵一次取樣（pressed＝1 按著）。事件依序寫進 out（最多 3 個），回傳個數。 */
int e1002_key_step(e1002_key *k, int pressed, uint32_t now_ms, uint8_t out[3]);

#ifdef __cplusplus
}
#endif

#endif
