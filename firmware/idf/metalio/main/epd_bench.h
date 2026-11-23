// 電子紙刷新的上機量測（Kconfig EW_EPD_BENCH，預設關）：每一種刷新模式各量幾次，log 一行一項（tag "epd_bench"），再畫一張鬼影測試圖給人拍照。
// 在節點啟動之前跑、阻塞到做完；只編進主映像（不進救援映像）。說明與判讀方式見 docs/metalio-epd-bench.md。
#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t *fb;                       // 480×800、每像素 1 byte（palette 索引）的暫存畫面（用節點的 framebuffer，量完節點會重新畫）
    const char *const *palette;        // 節點宣告的色名（索引 0＝white、1＝black）
    unsigned palette_count;
} epd_bench_env;

void epd_bench_run(const epd_bench_env *env);

#ifdef __cplusplus
}
#endif
