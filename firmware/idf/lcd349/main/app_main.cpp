// EdgeWeave 節點韌體：ESP-IDF 平台層（Waveshare ESP32-S3-Touch-LCD-3.49）。
//
// 只有平台相關的事：Wi-Fi、lwIP socket、面板、觸控、閒置關螢幕、深度睡眠、NVS、電池。
// 節點的行為（BorrowLink、認證、能力宣告、RPC、display.scene、睡眠循環）全在 firmware/node_core（可攜 C），
// 和 Linux 版（firmware/host）是同一份原始碼。
//
// 深睡醒來＝全新開機：開機 → 面板 → 連 Wi-Fi → node_run_cycle（醒了→等 app→畫→回報）→ 關螢幕 → 深睡。
// 桌上 USB 接著時不深睡（有線待命）：等序列魔術字／觸控／BOOT，閒置超過兩分鐘關螢幕，碰一下就回來。
//
// 這份程式 A 段只編譯，還沒在真機上跑過。上機要驗的事：
// - 螢幕方向（kRotation 在 board_display.hpp，讀回的畫面字是正的才對，不對就換 1）
// - 觸控座標（點鍵反白位置對不對，不對就換 kRotation，顯示和觸控是同一組）
// - 背光（出廠應該是亮的；如果全黑，先懷疑背光再懷疑驅動，不要直接去推 GPIO42）
// - BOOT 是不是 GPIO0（安全模式＋深睡喚醒都靠它，不對就改 board_buttons）
// 不要把 Wi-Fi 密碼、金鑰寫進 log。
#include <cerrno>
#include <cstdio>
#include <cstring>

#include "board_backlight.hpp"
#include "board_ble.hpp"
#include "board_battery.hpp"
#include "board_buttons.hpp"
#include "board_display.hpp"
#include "board_i2c.hpp"
#include "board_touch.hpp"
#include "driver/gpio.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/rtc_io.h"
#include "driver/usb_serial_jtag.h"
#include "hal/usb_serial_jtag_ll.h"
#include "esp_heap_caps.h"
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

extern "C" {
#include "node_core.h"
}
#include "board_lcd349.h" /* 由 firmware/tools/gen_board.py 從 boards 目錄的 toml 產生 */

static const char *TAG = "edgeweave";

namespace {

constexpr int kWifiTimeoutMs = 15000;
constexpr int kConnectTimeoutMs = 5000;
constexpr int kSafeModeHoldMs = 1500;
constexpr uint8_t kNodeKey[] = EW_NODE_KEY_BYTES;
constexpr int kGotIp = BIT(0);
constexpr int kWifiFail = BIT(1);

uint8_t *g_fb = nullptr;
node g_node;

struct State {
  int fd = -1;
  bool wifi_inited = false;
  EventGroupHandle_t events = nullptr;
  int retries = 0;
  int wake = NODE_WAKE_OTHER;
  bool button_down = false;
} S;

// 傳輸選擇（BLE 為主、Wi-Fi 按需）：開機先等 central，沒人來才開 Wi-Fi。
static bool g_ble = false;
static uint16_t g_ble_max = 0;
constexpr int kBleWaitMs = 8000;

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
    cfg.nvs_enable = 0;  // 不讓 Wi-Fi 把設定寫進 NVS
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
  // BLE 優先：central（host 的 bridge）已經連上並訂閱就走 BLE，Wi-Fi 完全不開。
  if (board::ble_wait_link(kBleWaitMs)) {
    g_ble = true;
    uint16_t m = board::ble_max_frame();
    g_ble_max = m != 0u ? m : 17u;  // 最小 ATT_MTU 23 一定有 17；再小就不合契約了
    ESP_LOGI(TAG, "ble link up, max frame %u", (unsigned)g_ble_max);
    return 0;
  }
  g_ble = false;
  board::ble_shutdown();  // 沒人連：關廣播省電，之後走 Wi-Fi
  ESP_LOGI(TAG, "no BLE central, falling back to Wi-Fi");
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
  if (g_ble) {
    return board::ble_send_stream(b, n) == 0 ? 0 : -1;
  }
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
  if (g_ble) {
    int r = board::ble_recv_stream(buf, cap, timeout_ms);
    if (r > 0) {
      return r;
    }
    return r < 0 ? -1 : NODE_RECV_TIMEOUT;
  }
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
  if (g_ble) {
    board::ble_reset_stream();  // 下個 session 從乾淨的 stream 開始（link 留著）
    return;
  }
  if (S.fd >= 0) {
    close(S.fd);
    S.fd = -1;
  }
  esp_wifi_stop();
}

uint32_t p_now(void *) { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

int p_random(void *, void *buf, size_t n) {
  esp_fill_random(buf, n);
  return 0;
}

// indexed framebuffer（palette 索引）→ lcd_board 轉向＋RGB565＋推上屏。
int p_present(void *, const uint8_t *fb, int w, int h) {
  if (w != board::kSceneW || h != board::kSceneH) {
    return -1;
  }
  const auto &spec = EDGEWEAVE_BOARD.scene;
  return board::display_present_indexed(fb, w, h, spec.palette, (int)spec.palette_count) ? 0 : -1;
}

int p_get(void *, const char *key, void *buf, size_t cap) {
  // "fb" 不存：110080 bytes 塞不進 NVS，而且 LCD 深睡本來就要重畫（面板斷電內容就沒了）。
  if (!strcmp(key, "fb")) {
    return -1;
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
    return -1;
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
  return -1;  // 百分比曲線還沒量；溫濕度這塊板子 Touch Bar 用不到
}

int p_wake(void *) { return S.wake; }

uint16_t p_max_frame(void *) { return g_ble ? g_ble_max : 0u; }  // BLE 才回報小上限；Wi-Fi 走預設

// BOOT：放開算一次 click（和電子紙同一個去彈跳寫法）。醒著等 app 的時候才會被呼叫。
int p_button(void *) {
  if (board::boot_pressed()) {
    if (!S.button_down) {
      S.button_down = true;
    }
    return 0;
  }
  if (S.button_down) {
    S.button_down = false;
    return 3;
  }
  return 0;
}

int p_touch(void *, int *kind, int *x, int *y) {
  return board::touch_poll(kind, x, y) ? 1 : 0;
}

// 睡到某時：先關螢幕（省電，面板留著亮就是白耗），再鎖 BOOT 的 RTC 上拉，最後深睡。
// RTC 上拉不鎖的話，GPIO0 睡著會浮空，ext1 一直看到喚醒條件，板子會開關機循環把電池耗光（電子紙踩過的坑）。
void p_sleep(void *, uint32_t seconds) {
  ESP_LOGI(TAG, "sleeping %u s", static_cast<unsigned>(seconds));
  board::display_off();
  rtc_gpio_pullup_en(GPIO_NUM_0);
  rtc_gpio_pulldown_dis(GPIO_NUM_0);
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
  esp_sleep_enable_ext1_wakeup_io(1ULL << GPIO_NUM_0, ESP_EXT1_WAKEUP_ANY_LOW);
  esp_deep_sleep_start();
}

void p_log(void *, const char *line) { ESP_LOGI(TAG, "%s", line); }

// ---- 有線待命（A）：USB Serial/JTAG 接著 host 就不深睡，在這裡等喚醒＋顧閒置關螢幕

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
      return 0;  // 讀不到序列：照逾時處理，核心會再判斷 USB 在不在
    }
    driver_ready = true;
  }
  const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
  while (esp_timer_get_time() < deadline) {
    if (!usb_serial_jtag_is_connected()) {
      return -1;
    }
    // 閒置檢查：超過兩分鐘沒動靜就關螢幕（不斷 Hub、不睡覺）。
    board::display_idle_check(p_now(nullptr));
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
        if (strstr(acc, "edgeweave-wake") != nullptr) {
          acc_len = 0;
          acc[0] = '\0';
          board::display_on();  // 叫起來了：有畫面就亮著
          return 1;
        }
      }
    }
    if (g_ble && !board::ble_connected()) {
      return -1;  // BLE 斷了：不要在這裡空等，回深睡重開乾淨的 session
    }
    if (board::boot_pressed()) {
      btn = true;
    } else if (btn) {
      btn = false;
      board::display_on();
      return 1;  // 待命中按一下 BOOT 也喚醒（B 段確認鍵存在）
    }
    int kind = 0, x = 0, y = 0;
    if (board::touch_poll(&kind, &x, &y)) {
      board::display_mark_activity();
      board::display_on();  // 碰一下就回來：先亮屏，再跑一輪讓 app 決定畫面
      return 1;
    }
  }
  return 0;
}

// ---- OTA（Molt）：和電子紙同一套（Hub-push＋裝置端 Session），槽佈局見 partitions.csv。

static ota::Session *g_session = nullptr;

int p_ota_begin(void *, uint32_t size) {
  if (g_session != nullptr) {
    return -1;
  }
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
  esp_err_t e = g_session->finish();
  delete g_session;
  g_session = nullptr;
  return e == ESP_OK ? 0 : -1;
}

void p_ota_abort(void *) {
  if (g_session != nullptr) {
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

void p_ota_mark_valid(void *) { (void)ota::mark_valid(); }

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

// 安全模式：開機後 BOOT 一直按著超過 1.5 秒 → 不睡覺、不連網、不寫 flash，只在序列埠上印字等著，
// 確保任何時候都能重新燒錄。（開機前就按住 BOOT 的話，ROM 會直接進下載模式，應用程式根本不跑。）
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
  // 有線待命的 USB 判斷靠 SOF（連線監控每 tick 看一次 SOF 有沒有來）。
  // SOF 中斷預設沒開：不開的話永遠判成沒接、有線也照樣深睡，桌上放著還要等計時醒來。
  // 這裡只開原始狀態位給監控看，不裝驅動、不影響 console 輸出。
  usb_serial_jtag_ll_ena_intr_mask(USB_SERIAL_JTAG_INTR_SOF);
  if (!board::display_init()) {
    ESP_LOGE(TAG, "display init failed");
  }
  if (!board::touch_init()) {
    ESP_LOGW(TAG, "touch init failed (display still works)");
  }
  board::battery_init();
  if (!board::ble_init()) {
    ESP_LOGW(TAG, "ble init failed; Wi-Fi only");
  }

  {
    const ota::SlotLayout layout = ota::slot_layout();
    ESP_LOGI(TAG, "molt slots=%d factory=%d rollback=%d receivable=%d min_bytes=%u",
             layout.ota_slot_count, layout.has_factory ? 1 : 0,
             layout.rollback_possible ? 1 : 0, layout.can_receive_update ? 1 : 0,
             (unsigned)layout.min_slot_bytes);
    if (ota::update_was_rejected()) {
      ESP_LOGW(TAG, "molt: previous update was rejected by bootloader");
    }
  }

  // framebuffer 110080 bytes：DRAM 放不下，放 PSRAM。
  g_fb = static_cast<uint8_t *>(heap_caps_malloc(EDGEWEAVE_FB_BYTES, MALLOC_CAP_SPIRAM));
  if (g_fb == nullptr) {
    ESP_LOGE(TAG, "no PSRAM for the frame buffer");
    p_sleep(nullptr, 3600);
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
  plat.poll_touch = p_touch;
  plat.transport_max_frame = p_max_frame;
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

  if (node_init(&g_node, &cfg, &plat, g_fb, EDGEWEAVE_FB_BYTES) != 0) {
    ESP_LOGE(TAG, "node_init failed");
    p_sleep(nullptr, 3600);
  }
  node_run_cycle(&g_node);  // 正常不會返回（結尾是深睡）
  p_sleep(nullptr, 900);    // 萬一返回了（平台錯誤）：睡一般的間隔再試
}
