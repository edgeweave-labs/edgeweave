// ED2208-GCA（E Ink Spectra 6，800×480）面板驅動：腳位、初始化序列、送畫面、等 BUSY。
// 初始化序列以 Seeed_GFX@592af1f 的 TFT_Drivers/ED2208_Init.h 為準（Zephyr display_ed2208_gca.c 逐位元組相同，ESPHome 的不一樣、不要混用）。
// 出處與位元組順序的查證見 SOURCE.md。驅動回報成功不算證據：每次刷新都量 BUSY 等了多久（board-bringup 鐵則 5）。
#ifndef ED2208_H
#define ED2208_H

#include <stddef.h>
#include <stdint.h>

#include "e1002_logic.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ED2208_WIDTH 800
#define ED2208_HEIGHT 480
#define ED2208_PACKED_BYTES ((ED2208_WIDTH / 2) * ED2208_HEIGHT) /* 4 bit 一像素，192,000 bytes */

typedef struct {
    uint32_t pon_ms;     /* 初始化結尾的 PON（0x04）等了多久 */
    uint32_t drf_ms;     /* DRF（0x12）刷新等了多久：正常約 15–20 秒；幾十毫秒就返回代表 BUSY 沒在動（極性錯或面板沒反應） */
    uint32_t pof_ms;     /* POF（0x02）等了多久 */
    uint32_t busy_ms;    /* 三者相加 */
    int timed_out;       /* 有任何一次等到逾時 */
} ed2208_stats;

/* 提供要送給面板的 packed 資料：把 offset 開始最多 max 個 byte 寫進 dst，回傳寫了幾個（0＝結束）。 */
typedef size_t (*ed2208_fill_fn)(void *ctx, size_t offset, uint8_t *dst, size_t max);

/* 一次完整刷新：重置 → 初始化序列 → PON（等 BUSY）→ DTM 送整張畫面 → DRF（等 BUSY）→ POF（等 BUSY）→ DSLP。
 * 面板睡著之後要再用一定要重置，所以每次刷新都從重置開始。0 成功；<0 失敗（SPI 或記憶體）。逾時不算失敗，記在 stats。 */
int ed2208_refresh(ed2208_fill_fn fill, void *ctx, ed2208_stats *stats);

/* 局部刷新：流程同 ed2208_refresh，只是 PON 之後先送 0x83（局部視窗）再送 DTM，DRF 之前再送一次 0x83、並把 CDI（0x50）改成 0xFF（border floating），
 * 只有視窗內的像素會被驅動，其他地方維持原樣。出處見 SOURCE.md「局部刷新」（GxEPD2 GxEPD2_730c_GDEP073E01.cpp；Seeed_GFX 對 ED2208 沒有視窗指令）。
 * win 要是 e1002_align_window 的結果（x 與寬都是 8 的倍數）；fill 的資料流是視窗的 packed 內容（每列 w/2 個 byte、共 h 列，見 e1002_pack_window），
 * 總長 (w/2)*h。**沒在真機驗過**。 */
int ed2208_refresh_window(ed2208_fill_fn fill, void *ctx, const e1002_rect *win, ed2208_stats *stats);

/* 等 BUSY 的每個輪詢週期（約 10 ms）呼叫一次的函式（NULL＝不呼叫）。刷新期間核心被阻塞、不會輪詢按鍵，板子層靠它在等的時候取樣按鍵（board_keys 的 keys_sample）。
 * hook 在呼叫 ed2208_refresh* 的那個 task 裡執行，要又快又不能阻塞。 */
void ed2208_set_idle_hook(void (*hook)(void));

/* 初始化序列（{命令, 參數個數, 參數...} 的連續表；不含 reset、PON）給 tests 對照。 */
extern const uint8_t ED2208_INIT_SEQ[];
extern const size_t ED2208_INIT_SEQ_LEN;

#ifdef __cplusplus
}
#endif

#endif
