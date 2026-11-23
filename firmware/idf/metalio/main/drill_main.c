#include "drill_main.h"

#include <stdlib.h>

#include "esp_log.h"
#include "sdkconfig.h"

void drill_panic_at_boot(void)
{
#if CONFIG_EW_DRILL_PANIC_AT_BOOT
    ESP_LOGE("drill", "EW_DRILL_PANIC_AT_BOOT: panicking on purpose (OTA drill)");
    abort();
#endif
}
