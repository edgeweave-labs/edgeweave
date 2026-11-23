/* factory 救援映像（Kconfig EW_RESCUE_IMAGE）的畫面與能力篩選。純 C、沒有平台標頭（主機上也編得過：tests/test_ota_drill.py）。
 * 救援映像只有 Wi-Fi、node_core（宣告 screen、sleep、fw、log）、Molt 收 OTA；畫面是全螢幕「救援模式 RESCUE」加版本、節點名稱、IP。
 * 同一個節點名稱與金鑰：Hub 認得它，推 OTA 進來就回到正常槽。這個檔案不碰 OTA（切 factory 走 node_core → 兼容層 → Molt）。 */
#ifndef RESCUE_MAIN_H
#define RESCUE_MAIN_H

#include <stddef.h>
#include <stdint.h>

#include <weave_scene.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 救援映像要宣告的能力（板子 toml 的 id）：1＝要，0＝不要（觸控、按鍵、電量這些救援用不到，也不讓它們壞了影響救援）。 */
int rescue_cap_wanted(const char *id);

/* 把救援畫面畫進 fb（palette 索引）。ip 為 NULL＝還沒有 IP。回傳 0＝成功，其他是 weave_status 的 code。
 * 長字串會被截短，不會超出畫面；不配置記憶體。 */
int rescue_render(const weave_spec *spec, uint8_t *fb, size_t fb_len, const char *version, const char *node, const char *ip);

#ifdef __cplusplus
}
#endif

#endif
