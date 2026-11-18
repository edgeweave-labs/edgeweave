// EdgeWeave 節點韌體：ESP-IDF 平台層（ESP32-S3 電子紙 1.54G）。
//
// 這裡只有「平台相關」的事：Wi-Fi、lwIP socket、面板、深度睡眠、NVS、感測器。
// 節點的行為（BorrowLink、認證、能力宣告、RPC、display.scene、睡眠循環）全在 firmware/node_core（可攜 C），
// 和 Linux 版（firmware/host）是同一份原始碼。
//
// 每次醒來都是一次全新開機（深睡醒來＝重開機）：開機 → 電源 → 連 Wi-Fi → node_run_cycle（醒了→等 app→畫→回報）→ 深睡。
//
// 這份程式沒有在真機上跑過（A 段只編譯）。上機要驗的事見 docs/sleep-cycle.md「真機才能驗的」。
// 不要把 Wi-Fi 密碼、金鑰寫進 log。
#include <cerrno>
#include <cstdio>
#include <cstring>

#include "board_battery.hpp"
#include "board_buttons.hpp"
#include "board_display.hpp"
#include "board_i2c.hpp"
#include "board_power.hpp"
#include "epaper_port.h"
#include "driver/gpio.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/usb_serial_jtag.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"

#include <molt/ota.hpp>
#include <molt/ota_layout.hpp>
#include <molt/ota_session.hpp>

#include <cstddef>
#include <new>

#include "edgeweave_config.h" /* Wi-Fi、Hub 位址、節點名稱與金鑰：bin/weave device build 產生，不在 repo 裡 */
#include "fbstore.h"

extern "C" {
#include "node_core.h"
}
#include "board_epd154g.h" /* 由 firmware/tools/gen_board.py 從 boards 目錄的 toml 產生 */

static const char *TAG = "edgeweave";

namespace {

constexpr int kWifiTimeoutMs = 15000;
constexpr int kConnectTimeoutMs = 5000;
constexpr int kSafeModeHoldMs = 1500;
constexpr uint8_t kNodeKey[] = EW_NODE_KEY_BYTES;
constexpr int kGotIp = BIT0;
constexpr int kWifiFail = BIT1;

uint8_t g_fb[EDGEWEAVE_FB_BYTES];
node g_node;

struct State {
  int fd = -1;
  bool wifi_inited = false;
  EventGroupHandle_t events = nullptr;
  int retries = 0;
  bool sensors_read = false;
  board::Shtc3Reading shtc3;
  int wake = NODE_WAKE_OTHER;
  bool button_down = false;
} S;

// ---- Wi-Fi

void wifi_event(void *, esp_event_base_t base, int32_t id, void *) {
  if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
    esp_wifi_connect();
  } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
    if (S.retries++ < 4) {
      esp_wifi_connect();
    } else {
      xEventGroupSetBits(S.events, kWifiFail);
    }
  } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
    xEventGroupSetBits(S.events, kGotIp);
  }
}

bool wifi_up() {
  if (!S.wifi_inited) {
    S.events = xEventGroupCreate();
    if (esp_netif_init() != ESP_OK || esp_event_loop_create_default() != ESP_OK) {
      return false;
    }
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    cfg.nvs_enable = 0;  // 不讓 Wi-Fi 把設定存進 NVS
    if (esp_wifi_init(&cfg) != ESP_OK) {
      return false;
    }
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, nullptr);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event, nullptr);
    esp_wifi_set_storage(WIFI_STORAGE_RAM);
    esp_wifi_set_mode(WIFI_MODE_STA);
    wifi_config_t wc = {};
    strncpy(reinterpret_cast<char *>(wc.sta.ssid), EW_WIFI_SSID, sizeof(wc.sta.ssid) - 1);
    strncpy(reinterpret_cast<char *>(wc.sta.password), EW_WIFI_PASSWORD, sizeof(wc.sta.password) - 1);
    wc.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    S.wifi_inited = true;
  }
  S.retries = 0;
  xEventGroupClearBits(S.events, kGotIp | kWifiFail);
  if (esp_wifi_start() != ESP_OK) {
    return false;
  }
  esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
  EventBits_t bits = xEventGroupWaitBits(S.events, kGotIp | kWifiFail, pdFALSE, pdFALSE, pdMS_TO_TICKS(kWifiTimeoutMs));
  return (bits & kGotIp) != 0;
}

// ---- 平台函式表

int p_connect(void *) {
  if (!wifi_up()) {
    ESP_LOGW(TAG, "wi-fi did not come up");
    esp_wifi_stop();
    return -1;
  }
  struct addrinfo hints = {};
  struct addrinfo *res = nullptr;
  char service[8];
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_STREAM;
  snprintf(service, sizeof(service), "%d", EW_HUB_PORT);
  if (getaddrinfo(EW_HUB_HOST, service, &hints, &res) != 0 || res == nullptr) {
    ESP_LOGW(TAG, "cannot resolve the hub address");
    esp_wifi_stop();
    return -1;
  }
  int fd = socket(res->ai_family, res->ai_socktype, 0);
  int rc = -1;
  if (fd >= 0) {
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    struct timeval tv = {kConnectTimeoutMs / 1000, 0};
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    rc = connect(fd, res->ai_addr, res->ai_addrlen);
    if (rc != 0) {
      close(fd);
      fd = -1;
    }
  }
  freeaddrinfo(res);
  if (fd < 0) {
    ESP_LOGW(TAG, "cannot reach the hub");
    esp_wifi_stop();
    return -1;
  }
  S.fd = fd;
  return 0;
}

int p_send(void *, const uint8_t *b, size_t n) {
  while (n != 0) {
    int w = send(S.fd, b, n, 0);
    if (w < 0) {
      if (errno == EINTR) {
        continue;
      }
      return -1;
    }
    b += w;
    n -= static_cast<size_t>(w);
  }
  return 0;
}

int p_recv(void *, uint8_t *buf, size_t cap, int timeout_ms) {
  fd_set rd;
  FD_ZERO(&rd);
  FD_SET(S.fd, &rd);
  struct timeval tv = {timeout_ms / 1000, (timeout_ms % 1000) * 1000};
  int r = select(S.fd + 1, &rd, nullptr, nullptr, &tv);
  if (r < 0) {
    return -1;
  }
  if (r == 0) {
    return NODE_RECV_TIMEOUT;
  }
  int n = recv(S.fd, buf, cap, 0);
  return n < 0 ? -1 : n;
}

void p_close(void *) {
  if (S.fd >= 0) {
    close(S.fd);
    S.fd = -1;
  }
  esp_wifi_stop();  // 之後面板刷新要 20 秒，無線電先關掉
}

uint32_t p_now(void *) { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

int p_random(void *, void *buf, size_t n) {
  esp_fill_random(buf, n);
  return 0;
}

// framebuffer（palette 索引，每像素 1 byte）→ 面板的 2 bit 色碼（4 像素一個 byte，高位在前）。
// 面板的色碼和我們的 palette 順序不同，所以依色名對應：black 0、white 1、yellow 2、red 3（epaper_port.h）。
int p_present(void *, const uint8_t *fb, int w, int h) {
  static uint8_t packed[EPD_BUFFER_SIZE];
  uint8_t map[16] = {};
  const auto &spec = EDGEWEAVE_BOARD.scene;
  for (unsigned i = 0; i < spec.palette_count && i < 16; ++i) {
    const char *name = spec.palette[i];
    map[i] = !strcmp(name, "black") ? 0 : !strcmp(name, "white") ? 1 : !strcmp(name, "yellow") ? 2 : !strcmp(name, "red") ? 3 : 1;
  }
  if (w != 200 || h != 200) {
    return -1;
  }
  memset(packed, 0, sizeof(packed));
  for (int i = 0; i < w * h; ++i) {
    packed[i >> 2] |= static_cast<uint8_t>(map[fb[i] & 15] << (6 - 2 * (i & 3)));
  }
  board::display_begin(board::Waveform::Full);
  board::display_push(packed);
  board::display_end();
  return 0;
}

int p_get(void *, const char *key, void *buf, size_t cap) {
  if (!strcmp(key, "fb")) {
    return fbstore_get(buf, cap);
  }
  nvs_handle_t h;
  if (nvs_open("edgeweave", NVS_READONLY, &h) != ESP_OK) {
    return -1;
  }
  size_t len = cap;
  esp_err_t e = nvs_get_blob(h, key, buf, &len);
  nvs_close(h);
  return e == ESP_OK ? static_cast<int>(len) : -1;
}

int p_put(void *, const char *key, const void *buf, size_t len) {
  if (!strcmp(key, "fb")) {
    return fbstore_put(buf, len);
  }
  nvs_handle_t h;
  if (nvs_open("edgeweave", NVS_READWRITE, &h) != ESP_OK) {
    return -1;
  }
  esp_err_t e = nvs_set_blob(h, key, buf, len);
  if (e == ESP_OK) {
    e = nvs_commit(h);
  }
  nvs_close(h);
  return e == ESP_OK ? 0 : -1;
}

int p_sensor(void *, int which, double *v) {
  // ESP-IDF 這段在有工具鏈的機器上編（`bin/weave device build`），和 host 版同一份 node_core 對同一份契約。
  if (which == NODE_SENSOR_BATTERY_MV) {
    uint32_t mv = board::battery_millivolts();
    if (mv == 0) {
      return -1;
    }
    *v = static_cast<double>(mv);
    return 0;
  }
  if (which == NODE_SENSOR_BATTERY) {
    uint32_t mv = board::battery_millivolts();
    if (mv == 0) {
      return -1;
    }
    *v = board::battery_percent(mv);
    return 0;
  }
  if (!S.sensors_read) {
    S.shtc3 = board::shtc3_read();
    S.sensors_read = true;
  }
  if (!S.shtc3.ok) {
    return -1;
  }
  *v = which == NODE_SENSOR_TEMP ? S.shtc3.temperature_c : S.shtc3.humidity_pct;
  return 0;
}

int p_wake(void *) { return S.wake; }

// BOOT：按下再放開 = click（30 ms 去彈跳）。醒著等 app 的時候才會被呼叫。
int p_button(void *) {
  static int low_samples = 0;
  if (board::boot_pressed()) {
    if (++low_samples >= 1 && !S.button_down) {
      S.button_down = true;
    }
    return 0;
  }
  low_samples = 0;
  if (S.button_down) {
    S.button_down = false;
    return 3;
  }
  return 0;
}

// 睡到某時。深睡會把所有 GPIO 隔離，GPIO17（VBAT 閂鎖）一放開整塊板子就斷電、再也醒不來，所以先鎖住（見 board_power.hpp）。
void p_sleep(void *, uint32_t seconds) {
  ESP_LOGI(TAG, "sleeping %u s", static_cast<unsigned>(seconds));
  board::buttons_arm_wake();
  board::power_hold_through_sleep();
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
  esp_sleep_enable_ext1_wakeup_io(1ULL << GPIO_NUM_0, ESP_EXT1_WAKEUP_ANY_LOW);
  esp_deep_sleep_start();
}

void p_log(void *, const char *line) { ESP_LOGI(TAG, "%s", line); }

// ---- 有線待命（A）：USB Serial/JTAG 接著 host 時不深睡，等序列魔術字喚醒

int p_wired_present(void *) { return usb_serial_jtag_is_connected() ? 1 : 0; }

int p_wired_wait(void *, int timeout_ms) {
  static bool driver_ready = false;
  static char acc[64];
  static size_t acc_len = 0;
  static bool btn = false;
  if (!driver_ready) {
    usb_serial_jtag_driver_config_t cfg = {};
    cfg.rx_buffer_size = 1024;
    cfg.tx_buffer_size = 256;
    esp_err_t e = usb_serial_jtag_driver_install(&cfg);
    if (e != ESP_OK && e != ESP_ERR_INVALID_STATE) {
      return 0;   // 讀不到序列：照逾時處理，核心會再判斷 USB 在不在
    }
    driver_ready = true;
  }
  const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
  while (esp_timer_get_time() < deadline) {
    if (!usb_serial_jtag_is_connected()) {
      return -1;
    }
    uint8_t buf[64];
    int n = usb_serial_jtag_read_bytes(buf, sizeof(buf), pdMS_TO_TICKS(20));
    if (n > 0) {
      for (int i = 0; i < n; ++i) {
        if (acc_len < sizeof(acc) - 1) {
          acc[acc_len++] = (char)buf[i];
          acc[acc_len] = '\0';
        } else {
          memmove(acc, acc + 1, sizeof(acc) - 2);
          acc[sizeof(acc) - 2] = (char)buf[i];
          acc[sizeof(acc) - 1] = '\0';
        }
        if (strstr(acc, "edgeweave-wake") != NULL) {
          acc_len = 0;
          acc[0] = '\0';
          return 1;
        }
      }
    }
    if (board::boot_pressed()) {
      btn = true;
    } else if (btn) {
      btn = false;
      return 1;   // 待命中按一下 BOOT 也喚醒
    }
  }
  return 0;
}

// ---- OTA（Molt）：寫入層走 ota::Session（先判頭、判過才抹槽；factory 永不寫入，中止安全）。
// 傳輸層（分塊、sha256、全檔驗證、進度）在 node_core，版本比對在 Hub（只認 GitHub release）。
// 進度回報沿用 node_core 的 10% 公告，不另設 Molt handler（設了會重複）。

static ota::Session *g_session = nullptr;

int p_ota_begin(void *, uint32_t size) {
  if (g_session != nullptr) {
    return -1;
  }
  // 槽不夠大直接拒收（和以前一樣的錯誤語意），免得收完才發現寫不下。
  const ota::SlotLayout layout = ota::slot_layout();
  if (!layout.can_receive_update || size > layout.min_slot_bytes) {
    return -1;
  }
  g_session = new (std::nothrow) ota::Session(size);
  return g_session != nullptr ? 0 : -1;
}

int p_ota_write(void *, uint32_t, const uint8_t *data, size_t len) {
  return (g_session != nullptr && g_session->write(data, len) == ESP_OK) ? 0 : -1;
}

int p_ota_finish(void *) {
  if (g_session == nullptr) {
    return -1;
  }
  esp_err_t e = g_session->finish();  // 指向新槽；呼叫端（node_core）負責重開機
  delete g_session;
  g_session = nullptr;
  return e == ESP_OK ? 0 : -1;
}

void p_ota_abort(void *) {
  if (g_session != nullptr) {
    g_session->abort();
    delete g_session;
    g_session = nullptr;
  }
}

void p_ota_info(void *, char *slot, size_t cap, int *pending) {
  const std::string name = ota::running_slot_name();
  snprintf(slot, cap, "%s", name.empty() ? "unknown" : name.c_str());
  bool readable = false;
  *pending = ota::pending_verify(readable) ? 1 : 0;
}

void p_ota_mark_valid(void *) {
  (void)ota::mark_valid();  // 只有 PENDING_VERIFY 時有意義，其他時候無害
}

void p_restart(void *) { esp_restart(); }

int wake_reason() {
  switch (esp_sleep_get_wakeup_cause()) {
    case ESP_SLEEP_WAKEUP_TIMER:
      return NODE_WAKE_TIMER;
    case ESP_SLEEP_WAKEUP_EXT1:
    case ESP_SLEEP_WAKEUP_GPIO:
      return NODE_WAKE_BUTTON;
    case ESP_SLEEP_WAKEUP_UNDEFINED:
      return NODE_WAKE_FIRST_BOOT;  // 冷開機（不是從深睡醒來）
    default:
      return NODE_WAKE_OTHER;
  }
}

// 安全模式：開機後 BOOT 一直按著超過 1.5 秒 → 不睡覺、不連網、不碰 flash，只在序列埠上印字等著，
// 確保任何時候都能重新燒錄。（開機前就按住 BOOT 的話，ROM 會直接進下載模式，應用程式根本不會跑。）
bool safe_mode_requested() {
  if (!board::boot_pressed()) {
    return false;
  }
  for (int waited = 0; waited < kSafeModeHoldMs; waited += 20) {
    vTaskDelay(pdMS_TO_TICKS(20));
    if (!board::boot_pressed()) {
      return false;
    }
  }
  return true;
}

[[noreturn]] void safe_mode() {
  for (;;) {
    ESP_LOGW(TAG, "SAFE MODE: not sleeping, no network, no flash writes. Reflash or press PWR to power off.");
    vTaskDelay(pdMS_TO_TICKS(5000));
  }
}

}  // namespace

extern "C" void app_main(void) {
  // 電源：先設好 GPIO 的暫存值，最後才放開深睡時鎖住的腳位（放開前寫的值只進暫存器、不到腳位；
  // 先放開會有一瞬間 GPIO17 是低電位，整塊板子斷電）。EPD 電源是低電位有效，所以先明確關掉再放開。
  board::power_init();
  board::power_vbat_on();
  board::power_epd_off();
  board::power_release_hold();
  board::buttons_init();
  S.wake = wake_reason();
  if (safe_mode_requested()) {
    safe_mode();
  }
  esp_err_t e = nvs_flash_init();
  if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    nvs_flash_erase();
    nvs_flash_init();
  }
  board::i2c_init();
  board::battery_init();

  {
    // Molt：開機先報槽位（能不能收更新、能不能回滾），看得見才不會在壞掉時才發現。
    // 回滾守衛由流程體現：宣告＋顯示成功後 mark_valid（見 node_core），宣告失敗就睡回去，
    // 下次喚醒（＝重開機）bootloader 自動回滾。這裡只留下拒收紀錄。
    const ota::SlotLayout layout = ota::slot_layout();
    ESP_LOGI(TAG, "molt slots=%d factory=%d rollback=%d receivable=%d min_bytes=%u",
             layout.ota_slot_count, layout.has_factory ? 1 : 0,
             layout.rollback_possible ? 1 : 0, layout.can_receive_update ? 1 : 0,
             (unsigned)layout.min_slot_bytes);
    if (ota::update_was_rejected()) {
      ESP_LOGW(TAG, "molt: previous update was rejected by bootloader");
    }
  }

  node_config cfg;
  node_config_defaults(&cfg);
  cfg.board = &EDGEWEAVE_BOARD;
  cfg.name = EW_NODE_NAME;
  cfg.key = kNodeKey;
  cfg.key_len = sizeof(kNodeKey);
  cfg.deep = 1;
  cfg.awake_forever = 0;
  cfg.fw_version = EW_FW_VERSION;

  node_platform plat;
  memset(&plat, 0, sizeof(plat));
  plat.net_connect = p_connect;
  plat.net_send = p_send;
  plat.net_recv = p_recv;
  plat.net_close = p_close;
  plat.now_ms = p_now;
  plat.random = p_random;
  plat.display_present = p_present;
  plat.store_get = p_get;
  plat.store_put = p_put;
  plat.read_sensor = p_sensor;
  plat.wake_reason = p_wake;
  plat.poll_button = p_button;
  plat.deep_sleep = p_sleep;
  plat.log = p_log;
  plat.wired_present = p_wired_present;
  plat.wired_wait = p_wired_wait;
  plat.ota_begin = p_ota_begin;
  plat.ota_write = p_ota_write;
  plat.ota_finish = p_ota_finish;
  plat.ota_abort = p_ota_abort;
  plat.ota_info = p_ota_info;
  plat.ota_mark_valid = p_ota_mark_valid;
  plat.restart = p_restart;

  if (node_init(&g_node, &cfg, &plat, g_fb, sizeof(g_fb)) != 0) {
    ESP_LOGE(TAG, "node_init failed");
    p_sleep(nullptr, 3600);
  }
  node_run_cycle(&g_node);   // 正常不會返回（結尾是深睡）
  p_sleep(nullptr, 900);     // 萬一返回了（平台錯誤）：睡一般的間隔再試
}
