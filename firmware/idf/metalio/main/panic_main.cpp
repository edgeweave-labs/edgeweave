// 見 panic_main.h。
#include "panic_main.h"

#include <cstdio>

#include "esp_core_dump.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_system.h"
#include "panic_record.h"
#include "sdkconfig.h"

namespace {

constexpr const char *kTag = "lastpanic";   // Hub 的 nodehealth 靠這個 tag 認這幾行（hub/nodehealth.py PANIC_TAG）

const char *reset_name(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT: return "int_wdt";
    case ESP_RST_TASK_WDT: return "task_wdt";
    case ESP_RST_WDT: return "other_wdt";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_SW: return "software";
    case ESP_RST_DEEPSLEEP: return "deep_sleep";
    case ESP_RST_POWERON: return "power_on";
    default: return "other";
  }
}

bool crash_reset(esp_reset_reason_t r) {
  return r == ESP_RST_PANIC || r == ESP_RST_INT_WDT || r == ESP_RST_TASK_WDT || r == ESP_RST_WDT;
}

}  // namespace

void panic_main_report(void) {
  const esp_reset_reason_t reset = esp_reset_reason();
#if CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH && CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF
  size_t addr = 0, size = 0;
  if (esp_core_dump_image_get(&addr, &size) != ESP_OK || esp_core_dump_image_check() != ESP_OK) {
    if (crash_reset(reset)) {
      ESP_LOGW(kTag, "reset=%s but there is no usable core dump (it did not fit the %u-byte coredump partition, was not written, or is unreadable)", reset_name(reset),
               static_cast<unsigned>(size));
    }
    return;
  }
  auto *sum = static_cast<esp_core_dump_summary_t *>(heap_caps_calloc(1, sizeof(esp_core_dump_summary_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (sum == nullptr) {
    sum = static_cast<esp_core_dump_summary_t *>(heap_caps_calloc(1, sizeof(esp_core_dump_summary_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  }
  if (sum == nullptr) {
    ESP_LOGW(kTag, "a core dump of %u bytes is in flash but there is no memory to read its summary; left in place", static_cast<unsigned>(size));
    return;
  }
  if (esp_core_dump_get_summary(sum) == ESP_OK) {
    ew_panic_in in = {};
    in.task = sum->exc_task;
    in.pc = sum->exc_pc;
    in.cause = sum->ex_info.exc_cause;
    in.vaddr = sum->ex_info.exc_vaddr;
    in.depth = sum->exc_bt_info.depth;
    in.corrupted = sum->exc_bt_info.corrupted ? 1 : 0;
    for (uint32_t i = 0; i < in.depth && i < EW_PANIC_BT_MAX; ++i) {
      in.bt[i] = sum->exc_bt_info.bt[i];
    }
    char sha[12];
    snprintf(sha, sizeof(sha), "%.8s", reinterpret_cast<const char *>(sum->app_elf_sha256));
    in.app_sha = sha;
    in.reset = reset_name(reset);
    static char lines[EW_PANIC_LINES][EW_PANIC_LINE];
    const int n = ew_panic_format(&in, lines, EW_PANIC_LINES);
    for (int i = 0; i < n; ++i) {
      ESP_LOGW(kTag, "%s", lines[i]);
    }
    esp_core_dump_image_erase();   // 一次當機只報一次
  } else {
    ESP_LOGW(kTag, "a core dump of %u bytes is in flash but its summary could not be read; erased", static_cast<unsigned>(size));
    esp_core_dump_image_erase();
  }
  heap_caps_free(sum);
#else
  (void)reset;
  (void)kTag;
#endif
}
