// node_core 的互斥鎖（plat.lock／plat.unlock）：之後 UI task（node_local_call）與網路 task（node_run_cycle）共用 node 的工作區時用。
// 這一版（v0.2.1）只有網路 task 一個人用，鎖不會有競爭，行為不變；系統層（T7）接上第二個 task 才真的用到。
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
