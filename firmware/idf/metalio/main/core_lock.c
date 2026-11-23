// node_core 的互斥鎖：FreeRTOS 互斥鎖（有優先權繼承）。規則見 firmware/node_core/node_core.h 的 plat.lock 說明：
// node_core 在處理收到的訊息、發布、本機呼叫、上屏與狀態存取時持鎖；net_recv 等待與等 ACK 絕不持鎖；不巢狀取鎖。
#include "core_lock.h"

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

static SemaphoreHandle_t s_mutex;

static void lock_take(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreTake(s_mutex, portMAX_DELAY);
}

static void lock_give(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreGive(s_mutex);
}

void core_lock_attach(node_platform *plat)
{
    if (s_mutex == NULL) {
        s_mutex = xSemaphoreCreateMutex();
    }
    if (s_mutex == NULL) {
        return;  // 配不到（記憶體不足）：不登記，node_core 照沒有鎖的行為跑（和這一版以前一樣）
    }
    plat->lock = lock_take;
    plat->unlock = lock_give;
}
