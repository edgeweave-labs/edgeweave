// 系統層與 Metalio 板子的接線。見 system_main.h。
#include "system_main.h"

#include <string.h>

#include "board_keys.hpp"
#include "board_power.hpp"
#include "board_sd.hpp"
#include "board_touch.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_attr.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "ew_system_idf.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_shell.h"
#include "power_main.h"
#include "power_policy.h"

namespace {

const char *TAG = "sys";
ew_system *g_sys = nullptr;
const node_platform *g_plat = nullptr;  // boot_info（重開機原因與次數）從這裡問，由 ew_compat 接 Molt

// 板子的固定按鍵索引（ML_KEYIDX_*，只用實體位置命名）→ 系統層的實體鍵（EW_PKEY_*）：位置對位置；鍵的用途由系統層的按鍵表決定（keyroute.c）。
int pkey_of(int board_key) {
  switch (board_key) {
    case ML_KEYIDX_LEFT: return EW_PKEY_LEFT;
    case ML_KEYIDX_MIDDLE: return EW_PKEY_MIDDLE;
    case ML_KEYIDX_RIGHT: return EW_PKEY_RIGHT;
    case ML_KEYIDX_VOL_UP: return EW_PKEY_VOL_UP;
    case ML_KEYIDX_VOL_DOWN: return EW_PKEY_VOL_DOWN;
    case ML_KEYIDX_SIDE: return EW_PKEY_SIDE;
    default: return -1;
  }
}

// 系統層的語意鍵 → 板子宣告的按鍵索引（Hub 上的 app 綁的是宣告出去的 input.button，語意名字和宣告的 id 一樣）
int board_key_of_role(int role) {
  switch (role) {
    case EW_ROLE_PREV: return ML_KEYIDX_MIDDLE;      // 出廠的按鍵表：中＝上一頁、右＝下一頁（宣告的 input.button 叫 prev／next，見 boards/metalio-e-ink4.toml）
    case EW_ROLE_NEXT: return ML_KEYIDX_RIGHT;
    case EW_ROLE_VOL_UP: return ML_KEYIDX_VOL_UP;
    case EW_ROLE_VOL_DOWN: return ML_KEYIDX_VOL_DOWN;
    default: return -1;
  }
}

void status_cb(void *, ew_status *st) {
  esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
  esp_netif_ip_info_t ip;
  st->wifi = sta != nullptr && esp_netif_get_ip_info(sta, &ip) == ESP_OK && ip.ip.addr != 0;
  st->battery = ml_battery_pct(board::battery_millivolts());
  st->boots = 0;
  st->reset = nullptr;
  if (g_plat != nullptr && g_plat->boot_info != nullptr) {
    const char *reset = nullptr;
    uint32_t boot = 0;
    g_plat->boot_info(g_plat->ctx, &reset, &boot);
    st->reset = reset;
    st->boots = boot;
  }
  st->heap_free_kb = static_cast<int>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024);
}

// ---- 開機鎖定（power_policy.h 的 ew_boot_locked）：這次開機的原因，和重開機前最後的鎖定狀態。
// 鎖定狀態放在 RTC 的 noinit 記憶體，一個字（高 24 位元是魔術數字，最低位元是 1＝鎖著）：軟體重開機（韌體更新）、當機之後仍在；斷電後內容不可信（魔術數字不對＝-1＝不知道）。
// 規則本身（誰鎖、誰不鎖）只在 ew_boot_locked 一個地方；這裡只換算原因、存取一個字。
constexpr uint32_t kLockMagic = 0xE10C4B00u;
RTC_NOINIT_ATTR uint32_t g_lock_rec;

int boot_kind() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return EW_BOOT_POWER_ON;
    case ESP_RST_SW: return EW_BOOT_SOFTWARE;
    case ESP_RST_DEEPSLEEP: return EW_BOOT_DEEP_SLEEP;
    case ESP_RST_PANIC:
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT:
    case ESP_RST_BROWNOUT: return EW_BOOT_CRASH;
    default: return EW_BOOT_UNKNOWN;
  }
}

int lock_load(void *) { return (g_lock_rec & 0xFFFFFF00u) == kLockMagic ? static_cast<int>(g_lock_rec & 1u) : -1; }

void lock_store(void *, int locked) { g_lock_rec = kLockMagic | (locked != 0 ? 1u : 0u); }

// 震動馬達（板子層 board::vibe_pulse）：haptic.pulse 能力的來源
int haptic_cb(int ms) {
  board::vibe_pulse(ms);
  return 0;
}

// 輸入 task：板子層的事件 → 系統層的投遞佇列。獨立於 ui task：app 卡在長迴圈時，左鍵（HOME）還是第一時間被看到並中止它。
void input_task(void *) {
  for (;;) {
    int k = 0, c = 0;
    while (board::keys_poll(&k, &c)) {
      const int pk = pkey_of(k);
      if (pk >= 0 && g_sys != nullptr) {
        ew_system_post_key(g_sys, pk, c);
      }
    }
    int kind = 0, x = 0, y = 0;
    while (board::touch_poll(&kind, &x, &y)) {
      if (g_sys != nullptr) {
        ew_system_post_touch(g_sys, kind, x, y);
      }
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

// ---- node_core 的 hook（ctx 是 node 的平台 ctx，這裡用全域的系統層）

void on_publish(void *, const char *cap, const char *data, const uint8_t *cbor, size_t len) {
  if (g_sys != nullptr) {
    ew_system_on_publish(g_sys, cap, data, cbor, len);
  }
}

int scene_gate(void *, int origin) {
  return g_sys != nullptr ? ew_system_scene_gate(g_sys, origin) : NODE_GATE_PASS;   // 系統層還沒起來：照舊畫
}

void scene_stash(void *, const uint8_t *cbor, size_t len) {
  if (g_sys != nullptr) {
    ew_system_scene_stash(g_sys, cbor, len);
  }
}

// 裝置上的 app 向 Hub 借能力：node_core 的 remote_next／remote_done／remote_data／hub_link 交給系統層（firmware/ew_system/remote.c）
int remote_next(void *, node_remote_req *out) {
  return g_sys != nullptr ? ew_system_remote_next(g_sys, out) : 0;
}

void remote_done(void *, uint32_t token, int ok, const uint8_t *result, size_t len, const char *error) {
  if (g_sys != nullptr) {
    ew_system_remote_done(g_sys, token, ok, result, len, error);
  }
}

void remote_data(void *, uint64_t source, uint16_t topic, const uint8_t *cbor, size_t len) {
  if (g_sys != nullptr) {
    ew_system_remote_data(g_sys, source, topic, cbor, len);
  }
}

void hub_link(void *, int up) {
  if (g_sys != nullptr) {
    ew_system_hub_changed(g_sys, up);   // 向 Hub 借來的能力：斷了收到 lost、呼叫回 offline；回來重新綁定、收到 found
  }
}

// Hub 上的 app 經節點發布首頁小工具（ui.widget）：node_core 的 ext_call 交給系統層
int ext_call(void *, const char *kind, const char *method, const uint8_t *args, size_t args_len, uint8_t *out, size_t out_cap, size_t *out_len) {
  return g_sys != nullptr ? ew_system_ext_call(g_sys, kind, method, args, args_len, out, out_cap, out_len) : -1;
}

}  // namespace

extern "C" {

void system_request_lock(void) {
  if (g_sys != nullptr) {
    ew_system_request_lock(g_sys);
  }
}

void system_power_click(void) {
  if (g_sys != nullptr) {
    ew_system_power_click(g_sys);
  }
}

void system_power_wake(void) {
  if (g_sys != nullptr) {
    ew_system_power_wake(g_sys);
  }
}

int system_lock_state(uint32_t *since_ms) {
  if (g_sys == nullptr) {
    if (since_ms != nullptr) {
      *since_ms = 0;
    }
    return EW_LOCK_OFF;
  }
  return ew_system_lock_state(g_sys, since_ms);
}

void system_timer_wake(void) {
  if (g_sys != nullptr) {
    ew_system_timer_wake(g_sys);
  }
}

void system_lock_redraw(void) {
  if (g_sys != nullptr) {
    ew_system_lock_redraw(g_sys);
  }
}

void system_lock_pause_clock(int paused) {
  if (g_sys != nullptr) {
    ew_system_lock_pause_clock(g_sys, paused);
  }
}

int system_lock_clock_paused(void) { return g_sys != nullptr ? ew_system_lock_clock_paused(g_sys) : 0; }

int system_busy(void) { return g_sys != nullptr ? ew_system_busy(g_sys) : 0; }

unsigned system_lock_ticks(void) { return g_sys != nullptr ? ew_system_lock_ticks(g_sys) : 0u; }

void system_latency_take(node_lat_record *out) {
  if (g_sys != nullptr) {
    ew_system_latency_take(g_sys, out);
  } else {
    memset(out, 0, sizeof(*out));
  }
}

void system_latency_commit(void) {
  if (g_sys != nullptr) {
    ew_system_latency_commit(g_sys);
  }
}

int system_poll_remote_key(int *board_key, int *code) {
  int role = 0;
  if (g_sys == nullptr || !ew_system_poll_key(g_sys, &role, code)) {
    return 0;
  }
  *board_key = board_key_of_role(role);
  return *board_key >= 0;
}

int system_poll_remote_touch(int *kind, int *x, int *y) {
  return g_sys != nullptr && ew_system_poll_touch(g_sys, kind, x, y) ? 1 : 0;
}

void system_attach(node_platform *plat) {
  plat->on_publish = on_publish;
  plat->scene_gate = scene_gate;
  plat->scene_stash = scene_stash;
  plat->ext_call = ext_call;
  plat->remote_next = remote_next;
  plat->remote_done = remote_done;
  plat->remote_data = remote_data;
  plat->hub_link = hub_link;
}

int system_keep_awake(void) {
  return g_sys != nullptr ? ew_system_keep_awake(g_sys) : 0;
}

// microSD（板子層）：系統層的 ui task 開機時呼叫，掛好之後才掃描 app；掛不上就只有內建與內建儲存的 app
int sd_mount_cb(const char *mount_point) { return board::sd_mount(mount_point) ? 0 : -1; }

// 24 小時電源帳讀的電源紀錄（和 woke.power 同一組計數，不取走互動延遲）
static int power_cb(void *, node_power_record *out) {
  power_main_counters(out);
  return 0;
}

int system_start(node *n, const node_platform *plat) {
  g_plat = plat;
  ew_system_idf_cfg cfg = {};
  cfg.node = n;
  cfg.shell = &EW_METALIO_SHELL;
  cfg.status = status_cb;
  cfg.power = power_cb;
  cfg.boot = boot_kind();
  cfg.lock_load = lock_load;
  cfg.lock_store = lock_store;
  cfg.haptic = haptic_cb;
  cfg.sd_mount = sd_mount_cb;
  g_sys = ew_system_idf_start(&cfg);
  if (g_sys == nullptr) {
    return -1;
  }
  if (xTaskCreate(input_task, "sys_input", 4096, nullptr, 6, nullptr) != pdPASS) {
    ESP_LOGW(TAG, "input task not started: keys and touch will not reach the system");
    return -1;
  }
  return 0;
}

void system_keymap(ew_keymap *out) {
  if (g_sys != nullptr) {
    ew_system_keymap_get(g_sys, out);
  } else {
    ew_keymap_default(&EW_METALIO_SHELL.keys, out);
  }
}

unsigned system_standby_min(void) {
  return g_sys != nullptr ? ew_system_standby_min(g_sys) : METALIO_POWER.standby_min_default;
}

int system_sync_mode(void) {
  return g_sys != nullptr ? ew_system_sync_mode(g_sys) : EW_SYNC_DEFAULT;
}

const char *system_device_title(void) {
  return g_sys != nullptr ? ew_system_device_title(g_sys) : EW_METALIO_SHELL.title_default;
}

void system_wifi_changed(int up) {
  if (g_sys != nullptr) {
    ew_system_wifi_changed(g_sys, up);
  }
}

}  // extern "C"
