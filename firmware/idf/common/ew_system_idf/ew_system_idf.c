/* ew_system 的 ESP-IDF 黏合。見 include/ew_system_idf.h。 */
#include "ew_system_idf.h"

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "ew_fonts.h"
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define UI_STACK_BYTES 24576

static const char *TAG = "sys";
static SemaphoreHandle_t s_mutex;
static SemaphoreHandle_t s_wake;
static ew_system *s_sys;
static ew_sysplat s_plat;

static uint32_t sys_now_ms(void *ctx)
{
    (void)ctx;
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* Lua heap、framebuffer 快照、緩衝都放 PSRAM（大東西不佔內部 RAM） */
static void *sys_alloc(void *ctx, void *ptr, size_t n)
{
    (void)ctx;
    if (n == 0) {
        heap_caps_free(ptr);
        return NULL;
    }
    return heap_caps_realloc(ptr, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
}

static void sys_log(void *ctx, const char *line)
{
    (void)ctx;
    ESP_LOGI(TAG, "%s", line);
}

static const ew_font *sys_font(void *ctx, int px)
{
    (void)ctx;
    return px >= 64 ? ew_fonts_digits() : ew_font_pick(ew_fonts_text(), px);
}

static void sys_lock(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreTake(s_mutex, portMAX_DELAY);
}

static void sys_unlock(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreGive(s_mutex);
}

static void sys_wake(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreGive(s_wake);     /* 二元號誌：已經給了就不會累積 */
}

static void ui_task(void *arg)
{
    (void)arg;
    const int64_t t0 = esp_timer_get_time();
    if (ew_system_start(s_sys) != 0) {
        ESP_LOGE(TAG, "no home app in this image");
    }
    ESP_LOGI(TAG, "home ready after %d ms; internal free %u", (int)((esp_timer_get_time() - t0) / 1000),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
    for (;;) {
        ew_system_step(s_sys);
        const int w = ew_system_wait_ms(s_sys);
        if (w != 0) {
            (void)xSemaphoreTake(s_wake, w < 0 ? portMAX_DELAY : pdMS_TO_TICKS(w) + 1);
        }
    }
}

ew_system *ew_system_idf_start(const ew_system_idf_cfg *cfg)
{
    if (s_sys != NULL || cfg == NULL || cfg->node == NULL) {
        return s_sys;
    }
    s_mutex = xSemaphoreCreateMutex();
    s_wake = xSemaphoreCreateBinary();
    if (s_mutex == NULL || s_wake == NULL || ew_fonts_init() != EW_FONT_OK) {
        if (s_mutex == NULL || s_wake == NULL) {
            ESP_LOGE(TAG, "cannot create the system layer locks");
            return NULL;
        }
        ESP_LOGW(TAG, "a built-in font failed its check; missing glyphs will be drawn as boxes");
    }
    memset(&s_plat, 0, sizeof(s_plat));
    s_plat.now_ms = sys_now_ms;
    s_plat.alloc = sys_alloc;
    s_plat.log = sys_log;
    s_plat.font_for_px = sys_font;
    s_plat.status = cfg->status;
    s_plat.ctx = cfg->status_ctx;       /* status 用；其他函式不看 ctx */
    s_plat.lock = sys_lock;
    s_plat.unlock = sys_unlock;
    s_plat.wake = sys_wake;
    s_plat.remote = cfg->remote;
    s_sys = ew_system_new(&s_plat, cfg->node);
    if (s_sys == NULL) {
        ESP_LOGE(TAG, "cannot create the system layer (no PSRAM?)");
        return NULL;
    }
    if (xTaskCreate(ui_task, "ui", UI_STACK_BYTES, NULL, 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "cannot start the ui task");
        ew_system_free(s_sys);
        s_sys = NULL;
        return NULL;
    }
    return s_sys;
}
