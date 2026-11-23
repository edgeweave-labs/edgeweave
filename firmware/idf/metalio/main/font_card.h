/* 開機測試圖的離線中文：「中文離線顯示 16px」（16 px）、「EdgeWeave 系統」（28 px）、「12:34」（96 px 數字）。
 * 由 ew_font 直接點陣化成 mask 元素，接在測試圖原本的元素後面，交給同一個場景渲染器畫。 */
#ifndef FONT_CARD_H
#define FONT_CARD_H

#include <weave_scene.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 把三行字當成 mask 元素接在 els[n] 之後（最多到 cap）；回傳新的元素個數。點陣放在這個檔案的靜態緩衝（下一次呼叫前有效）。
 * W×H 是場景尺寸（置中用）；y0 是第一行的上緣。字型沒有或放不下的行就略過，不當機。 */
unsigned font_card_add(weave_element *els, unsigned n, unsigned cap, int W, int H);

#ifdef __cplusplus
}
#endif

#endif
