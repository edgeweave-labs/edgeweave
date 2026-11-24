/* 關機畫面與低電量畫面（可攜 C，不經 Lua）。
 *
 * 關機畫面沿用原廠的概念（owner 2026-11-23：「原版韌體的關機畫面蠻不錯的，可以整合進來，但是把他們的 QR code 拿掉」）：關機後畫面留著一張按鍵說明圖，
 * 每顆實體鍵（右側四顆、底部三顆）旁邊印出**我們目前**的用途，位置對準實體鍵；原廠兩個 QR code 與品牌字樣拿掉，改放「已關機」、關機時間、關機時電量、
 * 關機前未完成的待辦（骨架：沒有待辦提供者就不印這一區）、「按住電源鍵開機」。版面參考介面設計稿 Shutdown 與原廠 tools/a2i1/bg_shutdown.png。
 * 這張圖由系統在關機前現畫（內容會變），不是固定圖檔；按鍵用途改了，關機圖跟著變（對照表 ew_keymap 和按鍵路由、設定頁讀同一份）。
 *
 * 為什麼用 C 畫、不用 Lua app：關機一定要成功，不能依賴可能正壞掉或記憶體用光的 Lua 執行環境（計畫 T10 的主控者決定）。
 * 做法：場景元素（遮罩＝ew_font 點陣化的字、圓角矩形、折線圖示）→ weave_render 畫進呼叫者給的 framebuffer。不配置 heap：暫存全放呼叫者給的工作區
 * （EW_SHUTDOWN_WORK_BYTES；裝置上放 PSRAM），放不下回錯誤碼、不寫越界、不動 framebuffer。
 */
#ifndef EW_SHUTDOWN_SCREEN_H
#define EW_SHUTDOWN_SCREEN_H

#include <stddef.h>
#include <stdint.h>

#include "ew_system.h"
#include "metalio_shell.h"
#include "ew_font.h"
#include "weave_scene.h"

#ifdef __cplusplus
extern "C" {
#endif

#define EW_SHUTDOWN_WORK_BYTES (48u * 1024u)   /* 工作區大小（元素表＋文字點陣）；最壞情況實測不到四分之三 */
#define EW_SHUTDOWN_MAX_TODOS 3                /* 待辦最多印三件 */
#define EW_SHUTDOWN_MAX_ELEMENTS 96            /* 場景元素上限（螢幕規格是 128，留餘裕給之後的版面） */
#define EW_SHUTDOWN_KEYS 7                     /* 左、中、右（蓋板）、音量＋、音量－、側上（個人助理），加電源鍵 */
#define EW_SHUTDOWN_KEY_POWER 6                /* 實體鍵的編號沿用 EW_PKEY_*（0–5）；電源鍵排在最後 */

/* 回傳碼 */
#define EW_SHUTDOWN_OK 0
#define EW_SHUTDOWN_E_ARG (-1)       /* 參數不對（NULL、framebuffer 太小…） */
#define EW_SHUTDOWN_E_FONT (-2)      /* 沒有 16 px 或 28 px 字型 */
#define EW_SHUTDOWN_E_WORK (-3)      /* 工作區或元素數不夠 */
#define EW_SHUTDOWN_E_SCENE (-4)     /* 場景渲染器拒絕（碼在 stats.weave_code） */

typedef struct {
    const weave_spec *spec;          /* 螢幕規格（直向 480×800、白／黑） */
    const ew_font *f16, *f28;        /* 內文與標題字型（韌體內嵌的備用字型） */
    void *work;                      /* 工作區（至少 EW_SHUTDOWN_WORK_BYTES） */
    size_t work_cap;
    uint8_t *pixels;                 /* 畫面（每像素 1 byte＝palette 索引） */
    size_t pixels_size;
} ew_shutdown_canvas;

enum { EW_SHUTDOWN_USER = 0, EW_SHUTDOWN_LOW_BATTERY = 1 };   /* 為什麼關機：人按的、電量過低 */

typedef struct {
    int reason;                      /* EW_SHUTDOWN_USER／EW_SHUTDOWN_LOW_BATTERY */
    const char *title;               /* 畫面上方的裝置名稱（黑底圓角標籤；NULL、空字串或太長＝"PDA"）。平台不寫死任何人的稱呼：由設定或節點名稱給 */
    ew_keymap keymap;                /* 目前的按鍵對照表（ew_system_keymap_get） */
    int has_time;                    /* 0＝沒有對時：不印時間 */
    int mon, day, hour, min;
    int battery_pct;                 /* 關機時電量；< 0＝不印 */
    const char *todos[EW_SHUTDOWN_MAX_TODOS];   /* 關機前未完成的待辦（UTF-8）；todo_n＝0 就不印這一區 */
    unsigned todo_n;
} ew_shutdown_info;

/* 除錯與測試用的統計（可傳 NULL） */
typedef struct {
    unsigned elements;               /* 場景元素數 */
    unsigned missing;                /* 字型缺字數（缺字畫方框；應該是 0） */
    unsigned max_mask_w, max_mask_h; /* 最大的遮罩（字）尺寸：用來證明沒有大圖（QR code） */
    unsigned work_used;              /* 工作區用掉多少 */
    int weave_code;                  /* 場景渲染器的結果（weave_code） */
    char texts[1024];                /* 畫上去的所有文字，每段一行 */
} ew_shutdown_stats;

/* 關機畫面。成功回 0 並把畫面畫進 cv->fb；失敗回負的 EW_SHUTDOWN_E_*，framebuffer 不動。 */
int ew_shutdown_render(const ew_shutdown_canvas *cv, const ew_shutdown_info *in, ew_shutdown_stats *st);

/* 低電量的全螢幕提示（原廠 battery_uv_shutdown.cc 的 ShowLowBatteryShutdownScreen：一行字，這裡加電池圖示與「請充電」）。
 * 提示停 batt_notice_ms（電源 profile）之後才走一般關機流程（畫關機畫面、脈衝）。battery_pct < 0＝不印電量。 */
int ew_lowbatt_render(const ew_shutdown_canvas *cv, int battery_pct, ew_shutdown_stats *st);

/* 某顆實體鍵（0–5＝EW_PKEY_*，6＝電源）在關機畫面上印的用途（UTF-8，靜態字串）。給測試與設定頁用。 */
const char *ew_shutdown_key_label(const ew_keymap *km, int key);

#ifdef __cplusplus
}
#endif

#endif
