/* 裝置端 Lua runtime 的開機自我測試：在自己的 task（內部 RAM 堆疊 16 KB）裡跑 ew_runtime_selftest，印一行結果。
 * 失敗只記 log，不影響開機（app_main 照常往下走）。
 *
 * 預設上限的校正（SPEC T1「主控者決定」）：每輪事件 500 萬條指令（rt_core.h 的 RT_DEFAULT_INSTR_LIMIT）。2026-11-24 真機量到 instr_per_s=2,584,386，
 * 所以 500 萬條約 2 秒（對齊 Hub 的 2 秒）；原先計畫的 2,000 萬條要 7.7 秒，太久。換板子或換時脈時用這一行的 instr_per_s 重新校正：預設值 = instr_per_s × 2。 */
#include "rt_selftest.h"

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "ew_runtime.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

static const char *TAG = "rt";

typedef struct {
    SemaphoreHandle_t done;
    ew_rt_selftest_report rep;
    int rc;
} selftest_job;

static void selftest_task(void *arg)
{
    selftest_job *j = (selftest_job *)arg;
    j->rc = ew_runtime_selftest(&j->rep);
    xSemaphoreGive(j->done);
    vTaskDelete(NULL);
}

void rt_selftest_run(void)
{
    static selftest_job job;
    job.done = xSemaphoreCreateBinary();
    if (job.done == NULL || xTaskCreate(selftest_task, "rt_selftest", 16384, &job, 5, NULL) != pdPASS) {
        ESP_LOGW(TAG, "rt selftest FAIL: cannot start the self test task");
        return;
    }
    if (xSemaphoreTake(job.done, pdMS_TO_TICKS(60000)) != pdTRUE) {
        ESP_LOGW(TAG, "rt selftest FAIL: timed out after 60 s");
        return;                       /* task 還在跑也不管它：開機不被卡住 */
    }
    vSemaphoreDelete(job.done);
    if (job.rc != 0) {
        ESP_LOGW(TAG, "rt selftest FAIL: %s", job.rep.failed != NULL ? job.rep.failed : "unknown");
        return;
    }
    ESP_LOGI(TAG, "rt selftest ok instr_per_s=%llu heap_peak=%u loop_stopped=%d bomb_stopped=%d internal_free=%u",
             (unsigned long long)job.rep.instr_per_s, (unsigned)job.rep.heap_peak, job.rep.loop_stopped, job.rep.bomb_stopped,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
}
