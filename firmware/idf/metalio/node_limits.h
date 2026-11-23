/* Metalio E-Ink 4 的節點核心容量（覆寫 firmware/node_core/node_core.h 的預設值）。
 * ESP-IDF 專案（CMakeLists.txt）用 `-include` 帶這個檔案；它是這些值唯一的家，tests/test_metalio_board.py 核對兩邊都有帶、而且容得下板子宣告的東西。
 * 接收緩衝與 framebuffer 放 PSRAM（app_main 用 heap_caps_malloc 配 node 結構與 framebuffer；DRAM 放不下）。 */
#ifndef METALIO_NODE_LIMITS_H
#define METALIO_NODE_LIMITS_H

/* 一則請求最大 128 KiB：display.scene.show 帶一張滿版 480×800 的 1 bpp 遮罩（48,000 bytes）加上最多 128 個元素。 */
#define NODE_RPC_MAX 131072
/* snapshot 回讀 480×800×1 byte ＝ 384,000 bytes。 */
#define NODE_FB_MAX 384000
/* 板子宣告 max_elements ＝ 128。 */
#define NODE_MAX_ELEMENTS 128
#define NODE_POOL_BYTES 8192

#endif
