// 裝置端 Lua runtime 的開機自我測試（Kconfig EW_RT_SELFTEST，預設開）。關掉時是空函式，app_main 不用 #if。
#pragma once
#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif
#if CONFIG_EW_RT_SELFTEST
void rt_selftest_run(void);
#else
static inline void rt_selftest_run(void) {}
#endif
#ifdef __cplusplus
}
#endif
