/* OTA 演練（docs/metalio-ota-drill.md 情境 3）：Kconfig EW_DRILL_PANIC_AT_BOOT 打開時，開機就 panic。
 * 新映像還沒被確認（PENDING_VERIFY）就重開機，bootloader 會把它標成壞的並退回舊槽。只給演練映像用（公告要 --drill、版號 drill-…）。 */
#ifndef DRILL_MAIN_H
#define DRILL_MAIN_H

#ifdef __cplusplus
extern "C" {
#endif

/* 沒開 EW_DRILL_PANIC_AT_BOOT 時什麼都不做。要在 ew_compat_init() 之後呼叫（panic 前的那行 log 才進遠端 log）。 */
void drill_panic_at_boot(void);

#ifdef __cplusplus
}
#endif

#endif
