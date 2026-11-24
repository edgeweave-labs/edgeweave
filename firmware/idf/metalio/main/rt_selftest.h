// 裝置端 Lua runtime 的開機自我測試（Kconfig EW_RT_SELFTEST，試驗用，預設關）。關掉時是空函式，app_main 不用 #if。
#pragma once
#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif
#if CONFIG_EW_RT_SELFTEST && !CONFIG_EW_RESCUE_IMAGE  // 救援映像不帶 runtime：自我測試不編、不呼叫
void rt_selftest_run(void);
#else
static inline void rt_selftest_run(void) {}
#endif
#ifdef __cplusplus
}
#endif
