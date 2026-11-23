// EdgeWeave 節點韌體：ESP-IDF 平台層（Seeed reTerminal E1002，7.3 吋六色電子紙 800×480）。
//
// 這裡只有「平台相關」的事：Wi-Fi、lwIP socket、面板、深度睡眠、NVS、感測器、按鍵。
// 節點的行為（BorrowLink、認證、能力宣告、RPC、display.scene、睡眠循環）全在 firmware/node_core（可攜 C），
// 和 Linux 版（firmware/host）是同一份原始碼。腳位、面板序列、按鍵、感測器都在板子層 components/e1002_board。
//
// 每次醒來都是一次全新開機（深睡醒來＝重開機）：開機 → 連 Wi-Fi → node_run_cycle（醒了→等 app→畫→回報）→ 深睡。
// 面板一次刷新約 15–20 秒，Wi-Fi 在刷新前就關掉（p_close）。
//
// 這份程式沒有在真機上跑過（A 段只編譯與主機測試）。上機要驗的事見 SOURCE.md 與 .agents/skills/board-bringup/boards/seeed-reterminal-e1002.md。
// 不要把 Wi-Fi 密碼、金鑰寫進 log。
#include <cerrno>
#include <cstdio>
#include <cstring>

#include "board_display.hpp"
#include "board_keys.hpp"
#include "board_outputs.hpp"
#include "board_power.hpp"
#include "board_sensors.hpp"
#include "driver/gpio.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_sleep.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"

#include <cstddef>
#include <new>

#include "edgeweave_config.h" /* Wi-Fi、Hub 位址、節點名稱與金鑰：bin/weave device build 產生，不在 repo 裡 */
#include "ew_compat.h"
#include "fbstore.h"

extern "C" {
#include "node_core.h"
}
#include "board_e1002.h" /* 由 firmware/tools/gen_board.py 從 boards/seeed-reterminal-e1002.toml 產生 */

static const char *TAG = "edgeweave";

namespace {

constexpr int kWifiTimeoutMs = 15000;
constexpr int kConnectTimeoutMs = 5000;
constexpr int kSafeModeHoldMs = 1500;
constexpr uint8_t kNodeKey[] = EW_NODE_KEY_BYTES;
constexpr int kGotIp = BIT0;
constexpr int kWifiFail = BIT1;

uint8_t *g_fb = nullptr;  // PSRAM：width*height bytes 的畫面，後面多一段給核心存檔時打包用（node_fb_needed）
node *g_node = nullptr;   // PSRAM：接收緩衝 256 KiB 在裡面（node_limits.h），DRAM 放不下

struct State {
  int fd = -1;
  bool wifi_inited = false;
  EventGroupHandle_t events = nullptr;
  int retries = 0;
  bool sensors_read = false;
  board::Climate climate;
  int wake = NODE_WAKE_OTHER;
  int wake_key = -1;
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

// framebuffer（palette 索引，每像素 1 byte）→ 面板：色名→面板色索引、打包、送出，全在板子層（e1002_logic、ed2208）。
// 會阻塞到刷新完成（約 15–20 秒）。收尾時刷的話，核心在呼叫之前已經關線、Wi-Fi 也關了；hold 生效中提早上屏（node_core 的 early_present_due）時連線和 Wi-Fi 是開著的，
// 這 20 秒不讀連線、不回請求（Hub 端的逾時已照這個調整），板子層在等 BUSY 時繼續取樣按鍵（board_keys 的 keys_sample）。
// 核心決定整頁還是局部（node_refresh_decide：沒變就不會走到這裡〔除非 partial_clean 要洗白〕、局部到 partial_max 次整頁、refresh 參數）；板子只負責照做。
int p_present_ex(void *, const uint8_t *fb, int w, int h, const node_present *info) {
  board::Present p;
  p.partial = info->partial != 0;
  p.x = info->rect.x;
  p.y = info->rect.y;
  p.w = info->rect.w;
  p.h = info->rect.h;
  p.partial_n = info->partial_n;
  return board::display_present(fb, w, h, EDGEWEAVE_BOARD.scene.palette, EDGEWEAVE_BOARD.scene.palette_count, &p);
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
  if (which == NODE_SENSOR_BATTERY_MV || which == NODE_SENSOR_BATTERY) {
    const uint32_t mv = board::battery_millivolts();
    if (mv == 0) {
      return -1;
    }
    *v = which == NODE_SENSOR_BATTERY_MV ? static_cast<double>(mv) : static_cast<double>(board::battery_percent(mv));
    return 0;
  }
  if (!S.sensors_read) {
    S.climate = board::sht40_read();
    S.sensors_read = true;
  }
  if (!S.climate.ok) {
    return -1;
  }
  *v = which == NODE_SENSOR_TEMP ? S.climate.temperature_c : S.climate.humidity_pct;
  return 0;
}

int p_wake(void *) { return S.wake; }

// 三顆鍵：每一顆各自的 down／up／click／long（去彈跳與長按在 e1002_logic）。醒著等 app 的時候才會被呼叫。
int p_key(void *, int *key, int *code) { return board::keys_poll(key, code) ? 1 : 0; }

int p_wake_key(void *) { return S.wake_key; }

int p_led(void *, const char *, int on) {
  board::led_set(on != 0);
  return 0;
}

int p_tone(void *, int hz, int ms) {
  board::tone_play(static_cast<uint32_t>(hz), static_cast<uint32_t>(ms));
  return 0;
}

// 睡到某時：計時器＋ KEY0..2 任一個變低（ext1）都會喚醒。深睡會把所有 GPIO 隔離，所以先把該鎖的腳鎖在安全電位。
void p_sleep(void *, uint32_t seconds) {
  ESP_LOGI(TAG, "sleeping %u s", static_cast<unsigned>(seconds));
  const uint64_t keys = board::keys_arm_wake();
  board::power_hold_through_sleep();
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
  esp_sleep_enable_ext1_wakeup_io(keys, ESP_EXT1_WAKEUP_ANY_LOW);
  esp_deep_sleep_start();
}

void p_log(void *, const char *line) { ESP_LOGI(TAG, "%s", line); }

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

// 安全模式：開機後 BOOT 一直按著超過 1.5 秒 → 不睡覺、不連網、不碰 flash，只在序列埠上印字等著。
// （開機前就按住 BOOT 的話，ROM 會直接進下載模式，應用程式根本不會跑。這塊板子的 USB 是 CH340，
// DTR／RTS 接 EN 和 GPIO0，esptool 任何時候都能自動進下載模式，所以這只是多一條不重開機的退路。）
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
    ESP_LOGW(TAG, "SAFE MODE: not sleeping, no network, no flash writes. Reflash or press RST.");
    vTaskDelay(pdMS_TO_TICKS(5000));
  }
}

}  // namespace

extern "C" void app_main(void) {
  ew_compat_init();  // 先於任何 log：遠端 log 緩衝掛上 ESP_LOG，並報告 OTA 分區（兼容層→Molt）
  board::power_init();
  board::keys_init();
  board::outputs_init();
  S.wake = wake_reason();
  S.wake_key = S.wake == NODE_WAKE_BUTTON ? board::keys_wake_index() : -1;
  if (safe_mode_requested()) {
    safe_mode();
  }
  esp_err_t e = nvs_flash_init();
  if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    nvs_flash_erase();
    nvs_flash_init();
  }
  board::sensors_init();

  g_fb = static_cast<uint8_t *>(heap_caps_malloc(node_fb_needed(&EDGEWEAVE_BOARD), MALLOC_CAP_SPIRAM));
  g_node = static_cast<node *>(heap_caps_calloc(1, sizeof(node), MALLOC_CAP_SPIRAM));
  if (g_fb == nullptr || g_node == nullptr) {
    ESP_LOGE(TAG, "no PSRAM for the frame buffer (%u bytes) or the node (%u bytes)", static_cast<unsigned>(node_fb_needed(&EDGEWEAVE_BOARD)),
             static_cast<unsigned>(sizeof(node)));
    p_sleep(nullptr, 3600);
  }

#if CONFIG_E1002_BOOT_TESTCARD
  // 冷開機（上電、按 RST、燒錄後重開；深睡醒來不算）先畫六條純色直條：黑白黃紅藍綠，由左到右。
  // 人眼一眼看得出面板有沒有動、顏色對不對；之後才交給正常流程（正常畫面會再刷新一次）。
  if (S.wake == NODE_WAKE_FIRST_BOOT) {
    board::display_testcard();
  }
#endif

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
  plat.display_present_ex = p_present_ex;
  plat.store_get = p_get;
  plat.store_put = p_put;
  plat.read_sensor = p_sensor;
  plat.wake_reason = p_wake;
  plat.poll_key = p_key;
  plat.wake_key = p_wake_key;
  plat.led_set = p_led;
  plat.tone_play = p_tone;
  plat.deep_sleep = p_sleep;
  plat.log = p_log;
  // 沒有 wired_present／wired_wait：USB 走 CH340（UART），晶片看不出有沒有接 USB 主機，所以一律照深睡循環走（見 SOURCE.md）。
  ew_compat_attach(&plat);  // OTA、遠端重開機、遠端 log：全在兼容層（接 Molt），板子層不碰

  if (node_init(g_node, &cfg, &plat, g_fb, node_fb_needed(&EDGEWEAVE_BOARD)) != 0) {
    ESP_LOGE(TAG, "node_init failed");
    p_sleep(nullptr, 3600);
  }
  node_run_cycle(g_node);   // 正常不會返回（結尾是深睡）
  p_sleep(nullptr, 900);     // 萬一返回了（平台錯誤）：睡一般的間隔再試
}
