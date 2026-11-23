// Metalio E-Ink 4 板子層的純函式：沒有 ESP-IDF、不讀硬體，主機上編成 .so 給 tests/test_metalio_board.py 驗。
// 驅動只負責把這裡算好的東西送到腳位上。出處（[CZ]＝原廠開源韌體 d12f481，[DEV]＝owner 這台的實機紀錄）見 SOURCE.md。
#ifndef METALIO_LOGIC_H
#define METALIO_LOGIC_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- 面板與場景的幾何 [CZ config.h DISPLAY_WIDTH／DISPLAY_HEIGHT；display_orient.cc]
 * 面板是橫向 800×480；EdgeWeave 的場景與觸控是直向 480×800（原廠 portrait：面板 px＝邏輯 y、面板 py＝479－邏輯 x）。 */
#define ML_PANEL_W 800
#define ML_PANEL_H 480
#define ML_LOGIC_W 480
#define ML_LOGIC_H 800
#define ML_PANEL_BYTES (ML_PANEL_W * ML_PANEL_H / 8) /* 48000：1 bpp，1＝白、0＝黑（原廠 VRAM 約定，0xFF＝白） */
#define ML_LOGIC_STRIDE (ML_LOGIC_W / 8)             /* 60：直向 1 bpp 每列的位元組數 */

/* 直向 480×800 的 1 bpp 畫面（MSB 在左、1＝白、每列 60 位元組）→ 面板 800×480 的 1 bpp 畫面（每列 100 位元組）。
 * 原廠：lv_adapter_display.cc OverlayDirty／BlitA2i1ToPanelFb：px＝ly、py＝ph－1－lx。dst 要 ML_PANEL_BYTES 位元組。 */
void ml_rot_portrait_to_panel(const uint8_t *src_480x800_1bpp, uint8_t *dst_800x480_1bpp);

/* framebuffer（每像素 1 byte＝palette 索引，直向 480×800，列優先）→ 面板 1 bpp。map[i]＝1：palette 第 i 色是白、0：黑。
 * 和「先打包成 1 bpp 再 ml_rot_portrait_to_panel」逐位元相同（測試核對），但不需要中間緩衝。 */
void ml_idx_to_panel(const uint8_t *idx_fb, const uint8_t map[16], uint8_t *dst_800x480_1bpp);

/* palette（色名陣列，索引就是 framebuffer 的值）→ map[16]：white→1、black→0。不認得的名字（或 count 超過 16）填 0（黑）並計數，
 * 回傳不認得的個數（0＝全部認得）；呼叫端要把它當錯誤記下來，不能默默顯示成黑色。 */
unsigned ml_build_map(const char *const *palette, unsigned count, uint8_t map[16]);

/* ---- 觸控座標分類 [CZ config.h TOUCH_VK_*；lv_adapter_display.cc HitVirtualKey] */
#define ML_VK_Y 900     /* 蓋板虛擬鍵的座標 Y（面板外；原廠要求 x、y 都完全相等） */
#define ML_VK_HOME_X 80
#define ML_VK_NEXT_X 240 /* 原廠 config.h 註解「下一页 X（盖板中）」 */
#define ML_VK_PREV_X 400 /* 原廠 config.h 註解「上一页 X（盖板右）」；原廠說明圖相反，待真機 */
#define ML_TOUCH_Y_MAX 4095 /* 觸控晶片的 12 bit 上限；再大的不是座標 */

enum { ML_TOUCH_NONE = 0, ML_TOUCH_SCREEN = 1, ML_KEY_HOME = 2, ML_KEY_PREV = 3, ML_KEY_NEXT = 4 };

/* 一個觸控點（晶片原生直向座標）→ 屏內觸控（座標原樣放進 out）、虛擬鍵（y≥800：依 x 最近的 80／240／400），或無效（x 越界、y 為負或超過晶片上限）。
 * 和原廠的差別（寫在 SOURCE.md）：原廠只認 (x,y) 恰好等於三個鍵的座標，我們對 y≥800 的點依 x 取最近的鍵。 */
int ml_touch_classify(int x, int y, int *out_x, int *out_y);

/* node_core 的按鍵順序＝boards/metalio-e-ink4.toml 裡 input.button 的宣告順序 */
enum { ML_KEYIDX_HOME = 0, ML_KEYIDX_PREV = 1, ML_KEYIDX_NEXT = 2, ML_KEYIDX_VOL_UP = 3, ML_KEYIDX_VOL_DOWN = 4, ML_KEYIDX_SIDE = 5, ML_KEY_COUNT = 6 };

/* ml_touch_classify 的結果（ML_KEY_*）→ 按鍵索引；不是鍵回 -1 */
int ml_key_index_of(int cls);

/* ---- 電量 [CZ bq27220_gauge.cc 的 kBatteryEmptyV／kBatteryFullV；docs/battery-soc-and-charge.md 第 2、3 節]
 * 電壓線性估算：3300 mV＝0%、4330 mV＝100%，之外夾住（不讀晶片的 SOC 暫存器：原廠說未標定）。
 * 原廠另有 60 點平均、單向步進、滿電 30 秒確認，那是畫面顯示層，這裡沒有做（見 SOURCE.md）。 */
#define ML_BATT_EMPTY_MV 3300
#define ML_BATT_FULL_MV 4330
int ml_bq27220_soc(uint16_t mv);

/* ---- SSD1677 [CZ esp_lcd_panel_ssd1677.c、esp_lcd_ssd1677_commands.h（SSD1677_EPD_OPT_PATH＝0）] */
#define ML_EPD_CMD_SWRST 0x12
#define ML_EPD_CMD_DRIVER_OUTPUT 0x01
#define ML_EPD_CMD_GATE_VOLTAGE 0x03
#define ML_EPD_CMD_SOURCE_VOLTAGE 0x04
#define ML_EPD_CMD_BOOSTER 0x0C
#define ML_EPD_CMD_DEEP_SLEEP 0x10
#define ML_EPD_CMD_ENTRY_MODE 0x11
#define ML_EPD_CMD_TEMP_SENSOR 0x18
#define ML_EPD_CMD_ACTIVATE 0x20
#define ML_EPD_CMD_CTRL1 0x21
#define ML_EPD_CMD_CTRL2 0x22
#define ML_EPD_CMD_WRITE_BW 0x24
#define ML_EPD_CMD_WRITE_RED 0x26
#define ML_EPD_CMD_VCOM 0x2C
#define ML_EPD_CMD_LUT 0x32
#define ML_EPD_CMD_PING_PONG 0x37
#define ML_EPD_CMD_BORDER 0x3C
#define ML_EPD_CMD_POST_FULL 0x3F
#define ML_EPD_CMD_RAMX 0x44
#define ML_EPD_CMD_RAMY 0x45
#define ML_EPD_CMD_XCOUNTER 0x4E
#define ML_EPD_CMD_YCOUNTER 0x4F
#define ML_EPD_CTRL2_FULL 0xC7     /* MCU LUT 全刷 */
#define ML_EPD_CTRL2_PARTIAL 0xCF  /* MCU LUT 局刷 */
#define ML_EPD_BORDER_FULL 0x01
#define ML_EPD_BORDER_PARTIAL 0x80 /* 局刷前：邊框 floating（epaper_panel_prepare_for_partial） */
#define ML_EPD_DEEP_SLEEP_PARAM 0x01
#define ML_EPD_POST_FULL_PARAM 0x01
#define ML_EPD_ENTRY_XINC_YDEC 0x01
#define ML_EPD_LUT_WAVE_BYTES 105
#define ML_EPD_LUT_BYTES 112

/* 初始化序列（epaper_panel_init 的 SWRST 之後到 LUT 之前）的第 i 步：命令、參數、參數個數、送完之後等幾毫秒。
 * 回傳 0＝有這一步、-1＝沒有（序列結束）。params 要 16 位元組。步驟：
 *   0 SWRST（無參數，等 10 ms）→ 1 TEMP_SENSOR → 2 PING_PONG（10 byte）→ 3 BOOSTER → 4 DRIVER_OUTPUT → 5 BORDER。
 * 之後由驅動做：載入快刷 LUT（VCOM／GATE／SOURCE／LUT，等 BUSY）→ 設 RAM 視窗（整面板）。 */
typedef struct {
    uint8_t cmd;
    uint8_t n;
    uint8_t params[16];
    uint16_t delay_ms;
} ml_epd_step;
int ml_epd_init_step(unsigned i, ml_epd_step *out);

/* RAM 視窗（epaper_set_ram_area）：資料進入模式固定 XY_INC_Y_DEC；out 依序是
 *   RAMX 4 byte、RAMY 4 byte、X 計數器 2 byte、Y 計數器 2 byte。x、y、w、h 是面板座標。 */
void ml_epd_ram_area(unsigned x, unsigned y, unsigned w, unsigned h, uint8_t ramx[4], uint8_t ramy[4], uint8_t xc[2], uint8_t yc[2]);

/* 一次 LUT 載入送出的四筆：VCOM（lut[109]）、GATE（lut[105]）、SOURCE（lut[106..108]）、LUT 波形（lut[0..104]）。 */
typedef struct {
    uint8_t vcom, gate, source[3];
} ml_epd_lut_regs;
void ml_epd_lut_regs_of(const uint8_t lut[ML_EPD_LUT_BYTES], ml_epd_lut_regs *out);

/* ---- 刷新規劃：第一次（面板內容不明）、上一次失敗、連續局刷達上限、或呼叫端要整頁，就整頁；其餘局部。
 * 原廠 kPartialsPerFull＝15（LVGL 用）；我們的上限來自 node_core 的 partial_max（板子 toml 的 4），這裡只做「面板是否有可靠的上一幀」的判斷。 */
enum { ML_EPD_FULL = 0, ML_EPD_PARTIAL = 1 };
int ml_epd_plan(int want_partial, int panel_known, int last_failed);

/* ---- 按鍵（低電位＝按下；虛擬鍵由觸控分類給 pressed）：去彈跳 30 ms、按住 800 ms 發一次 long；放開發 up，沒發過 long 就再發 click */
#define ML_KEY_DEBOUNCE_MS 30u
#define ML_KEY_LONG_MS 800u
enum { ML_KEY_EV_NONE = 0, ML_KEY_EV_DOWN = 1, ML_KEY_EV_UP = 2, ML_KEY_EV_CLICK = 3, ML_KEY_EV_LONG = 4 }; /* 和 node_core 的 poll_key 同數字 */

typedef struct {
    uint8_t stable;   /* 去彈跳後的狀態：1＝按著 */
    uint8_t cand;     /* 正在觀察的新狀態 */
    uint8_t long_sent;
    uint32_t cand_ms;
    uint32_t down_ms;
} ml_key;

void ml_key_init(ml_key *k);
/* 餵一次取樣（pressed＝1 按著）。事件依序寫進 out（最多 3 個），回傳個數。 */
int ml_key_step(ml_key *k, int pressed, uint32_t now_ms, uint8_t out[3]);
/* 同上，但長按門檻 long_ms 由呼叫端給（電源鍵用 ML_PWR_LONG_MS；ml_key_step 用 ML_KEY_LONG_MS）。 */
int ml_key_step_ex(ml_key *k, int pressed, uint32_t now_ms, uint32_t long_ms, uint8_t out[3]);

/* ---- 電源鍵（GPIO3，系統專用：不送給 node_core）[CZ power_policy.h:23 kPowerLongPressMs＝3000；input/metalio_buttons.cc:67,115-121]
 * 事件和一般鍵相同（1 down、2 up、3 click、4 long），長按在按住滿 ML_PWR_LONG_MS 的那一刻就發、不等放開。
 * 開機時已經按著（held_at_boot）：從按下到放開的所有事件（包含放開那一下與它帶來的 click）都吞掉，放開之後才開始認（原廠 power_key.suppress／swallow_click）。
 * 被電源鍵叫醒（light sleep）：ml_pwrkey_wake 之後，這一次按壓的 click 吞掉（它只是叫醒，不再當成「進待機」），long 照常（待機中長按照樣關機）。 */
#define ML_PWR_LONG_MS 3000u
typedef struct {
    ml_key k;
    uint8_t suppress;   /* 開機時按著：到放開為止全部吞掉 */
    uint8_t swallow;    /* 叫醒的那次按壓：吞掉 click，放開（或根本沒按成）就解除 */
} ml_pwrkey;
void ml_pwrkey_init(ml_pwrkey *p, int held_at_boot);
void ml_pwrkey_wake(ml_pwrkey *p, int held_now);
int ml_pwrkey_step(ml_pwrkey *p, int pressed, uint32_t now_ms, uint8_t out[3]);

/* ---- I2C 單次逾時的處理（SOURCE.md 偏差 21）：原廠讀電量計逾時 50 ms、不重試、失敗一次就當這次沒讀到。
 * 我們的差別：逾時（不是 NACK）才重試，最多 ML_I2C_RETRY_MAX 次；重試成功不算失敗（不累計匯流排恢復計數、不記 W）。
 * is_timeout＝錯誤碼是 ESP_ERR_TIMEOUT；attempts_done＝這一次讀取已經做過幾次（第一次失敗時是 1）。 */
#define ML_I2C_RETRY_MAX 1u
int ml_i2c_should_retry(int is_timeout, unsigned attempts_done);

/* ---- light sleep 的喚醒來源（SPEC §4.2）[CZ power_hw.cc:402-456；偏差見 SOURCE.md 22]
 * bit：POWER（GPIO3）、TOUCH（GPIO1，CST816S INT）、EXP（GPIO2，TCA9555 INT：音量鍵）、SIDE（GPIO0）。全部低電位叫醒。
 * want＝想開的來源，low_now＝現在已經是低電位的腳。回 1＝這一次不睡（電源鍵或側鍵正被按著：那是一個還沒處理完的輸入，睡下去會立刻被它叫醒）。
 * 回 0＝可以睡：*enable＝實際要開的來源（現在已經低的不開，不然一睡就醒）；*stuck＝想開、但現在就是低電位而被擋掉的（觸控 INT 或 TCA9555 INT 卡住，要記 log）。 */
enum { ML_WAKE_POWER = 1, ML_WAKE_TOUCH = 2, ML_WAKE_EXP = 4, ML_WAKE_SIDE = 8, ML_WAKE_UNKNOWN = 16 /* GPIO 叫醒、但醒來讀的時候已經放開，不知道是哪一腳（S3 沒有狀態暫存器） */ };
int ml_ls_plan(uint32_t want, uint32_t low_now, uint32_t *enable, uint32_t *stuck);

/* ---- PCF8563 時間暫存器（7 個位元組，從 0x02 起）[CZ main/boards/common/sensor/pcf8563.cc GetTime／SetTime]
 * 秒（bit7＝VL，1＝晶片曾斷電、時間不可信）、分、時、日、星期（0＝日）、月（bit7＝世紀）、年（2000＋yy，BCD）。存的是本地時間。 */
typedef struct {
    int year;   /* 2000–2099 */
    int mon;    /* 1–12 */
    int day;    /* 1–31 */
    int wday;   /* 0–6，0＝星期日 */
    int hour, min, sec;
} ml_datetime;
/* 解碼：0＝可信；1＝VL 為 1（仍然解出內容，但時間不可信）；-1＝不是合法的日期（BCD 錯、超出範圍；不看星期，原廠也不看）。 */
int ml_pcf8563_decode(const uint8_t raw[7], ml_datetime *out);
/* 編碼：0＝成功（秒的 bit7 寫 0＝清掉 VL）；-1＝年份不在 2000–2099 或欄位超出範圍。星期用 wday％7（原廠 SetTime）。 */
int ml_pcf8563_encode(const ml_datetime *in, uint8_t raw[7]);

/* ---- 觸控事件流：把「有沒有接觸＋座標」整理成 down、move（節流）、up、tap（和契約 TouchKind 同數字）。
 * 規則（同 lcd349 的 touch_stream.h，簡化）：每次接觸依序送 down、0 或多個 move、up；up 之前要連續 ML_TS_RELEASE_MS 沒有接觸才算放開
 * （輪詢漏讀一次不會變成 up／down 成對）；move 距上一筆送出的 down／move 至少 ML_TS_MOVE_MIN_MS 而且位移至少 ML_TS_MOVE_MIN_PX；
 * 整段接觸最大位移 < ML_TS_TAP_MAX_PX 且 < ML_TS_TAP_MAX_MS：up 之後另送一個 tap（座標是按下的位置）。一次最多回一個事件。 */
#define ML_TS_RELEASE_MS 30u
#define ML_TS_MOVE_MIN_MS 50u
#define ML_TS_MOVE_MIN_PX 4
#define ML_TS_TAP_MAX_PX 8
#define ML_TS_TAP_MAX_MS 400u
enum { ML_TS_NONE = 0, ML_TS_TAP = 1, ML_TS_DOWN = 2, ML_TS_MOVE = 3, ML_TS_UP = 4 };

typedef struct {
    int kind, x, y;
} ml_ts_event;

typedef struct {
    int active;
    int x, y;                       /* 最近一次有接觸的座標 */
    int down_x, down_y;
    uint32_t down_ms, last_contact_ms;
    int max_d2;
    int sent_x, sent_y;
    uint32_t sent_ms;
    int tap_pending, tap_x, tap_y;
} ml_ts;

void ml_ts_init(ml_ts *s);
int ml_ts_step(ml_ts *s, int contact, int x, int y, uint32_t now_ms, ml_ts_event *out);

#ifdef __cplusplus
}
#endif

#endif
