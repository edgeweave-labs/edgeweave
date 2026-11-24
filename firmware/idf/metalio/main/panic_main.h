// 上一次當機的紀錄（firmware/ew_system/panic_record.h 管文字，這裡管接線）。
// 當機時 ESP-IDF 把 core dump 寫進 flash 的 coredump 分區（partitions.csv 本來就有，64 KB，不動分區表、不動 OTA 槽）；
// 下一次開機這裡把它的摘要（當機的 task、例外原因、PC、回溯位址）寫進遠端 log（tag lastpanic），讀完就擦掉，所以一次當機只報一次。
// Hub 的 nodehealth 在「異常開機」那一刻從 log 讀走（hub/nodehealth.py），`weave device health` 顯示；不需要接 USB。
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

// 要在 ew_compat_init() 之後呼叫（遠端 log 要先掛上）、越早越好：log 越早寫，Hub 讀的時候越不會被後來的開機 log 擠出視窗。
// 沒有 core dump 但這次開機是當機類原因時，也寫一行說明（沒寫成、放不下、讀不出來），好讓「沒有回溯」本身有證據。
void panic_main_report(void);

#ifdef __cplusplus
}
#endif
