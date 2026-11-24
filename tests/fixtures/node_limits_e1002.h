/* reTerminal E1002 的節點核心容量（覆寫 firmware/node_core/node_core.h 的預設值）。
 * Makefile 的主機建置（build/fw/edgeweave-node-host-e1002）與 ESP-IDF 專案（CMakeLists.txt）都用 `-include` 帶同一個檔案：
 * 這是 E1002 這些值唯一的家，tests/test_e1002_board.py 核對兩邊都有帶、而且容得下板子宣告的東西。
 * 接收緩衝與 framebuffer 放 PSRAM（app_main 用 heap_caps_malloc 配 node 結構與 framebuffer；DRAM 放不下）。 */
#ifndef E1002_NODE_LIMITS_H
#define E1002_NODE_LIMITS_H

/* 一則請求最大 256 KiB：display.scene.show 帶一整張 800×480 的圖（4 bpp ＝ 192,000 bytes）加上最多 120 個元素。 */
#define NODE_RPC_MAX 262144
/* snapshot 回讀 800×480×1 byte ＝ 384,000 bytes。 */
#define NODE_FB_MAX 384000
/* 板子宣告 max_elements ＝ 120（相框＋文字疊在圖上要用到的）。 */
#define NODE_MAX_ELEMENTS 128
#define NODE_POOL_BYTES 8192

#endif
