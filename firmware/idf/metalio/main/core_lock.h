// node_core 的互斥鎖（plat.lock／plat.unlock）：UI task（node_local_call）與網路 task（node_run_cycle）共用 node 的工作區。
#pragma once

#include "node_core.h"

#ifdef __cplusplus
extern "C" {
#endif

// 建立互斥鎖並填 plat->lock／unlock。node_core 不巢狀取鎖、等網路時不持鎖，所以用一般（非遞迴）互斥鎖。
void core_lock_attach(node_platform *plat);

#ifdef __cplusplus
}
#endif
