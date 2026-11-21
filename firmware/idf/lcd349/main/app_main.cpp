// EdgeWeave 節點韌體：ESP-IDF 平台層（Waveshare ESP32-S3-Touch-LCD-3.49）。
//
// 只有平台相關的事：Wi-Fi、lwIP socket、面板、觸控、閒置關螢幕、深度睡眠、NVS、電池。
// 節點的行為（BorrowLink、認證、能力宣告、RPC、display.scene、睡眠循環）全在 firmware/node_core（可攜 C），
// 和 Linux 版（firmware/host）是同一份原始碼。
//
// 深睡醒來＝全新開機：開機 → 面板 → 連 Wi-Fi → node_run_cycle（醒了→等 app→畫→回報）→ 關螢幕 → 深睡。
// 桌上 USB 接著時不深睡（有線待命）：等序列魔術字／觸控／BOOT，閒置超過兩分鐘關螢幕，碰一下就回來。
// 電池模式（owner 裁示 R10，cfg.battery_mode）：沒有 USB、螢幕亮著時節點不收尾這一輪、不深睡，連線一直開著（觸控、畫面、RPC 照常流動），
// 到閒置計時（display.backlight.idle，預設 60 秒；永不＝0 在電池上封頂 300 秒）或 off 把螢幕關掉才收尾、照常睡。
// 睡覺時的喚醒源：定時、BOOT（GPIO0）、觸控（觸控 INT → TCA9554 EXIO0 → 它的 INT 輸出 → GPIO8，低電位有效）；
// 定時喚醒不亮螢幕，BOOT／觸控喚醒亮螢幕並馬上開一輪（規則與純函式見 boot_wake.h）。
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
#include "board_expander.hpp"
#include "board_ble.hpp"
#include "board_battery.hpp"
#include "board_buttons.hpp"
#include "board_display.hpp"
#include "board_i2c.hpp"
#include "board_touch.hpp"
#include "ble_retry.h"
#include "touch_replay.h"
#include "touch_wake.h"
#include "boot_wake.h"
#include "ew_compat.h"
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
#include "esp_attr.h"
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
  ew_boot_plan plan = {};       // 這次開機的醒來規則（boot_wake.h）：醒來原因、螢幕亮不亮、why、要不要吃掉叫醒的接觸
  bool touch_seen = false;      // 這次觸控喚醒確認過是真的碰到（沒確認的雜訊喚醒睡前記進連續次數）
  bool early_touch = false;     // 開機最早讀擴充器就看到觸控的證據（boot_wake.h 的 ew_touch_early）
} S;

static_assert(EW_NW_FIRST_BOOT == NODE_WAKE_FIRST_BOOT && EW_NW_TIMER == NODE_WAKE_TIMER && EW_NW_BUTTON == NODE_WAKE_BUTTON &&
                  EW_NW_OTHER == NODE_WAKE_OTHER,
              "boot_wake.h must use node_core's wake reasons");
static_assert(EW_WHY_TOUCH == static_cast<int>(board::ScreenWhy::Touch) && EW_WHY_BUTTON == static_cast<int>(board::ScreenWhy::Button) &&
                  EW_WHY_IDLE == static_cast<int>(board::ScreenWhy::Idle) && EW_WHY_OFF == static_cast<int>(board::ScreenWhy::Off) &&
                  EW_WHY_BOOT == static_cast<int>(board::ScreenWhy::Boot) && EW_WHY_APP == static_cast<int>(board::ScreenWhy::App),
              "boot_wake.h must use the contract's ScreenWhy order");
static_assert(EW_EXIO_INT_GPIO == board::kExioIntGpio && EW_BOOT_GPIO == 0, "boot_wake.h wake pins must match the board layer");

// 觸控喚醒雜訊的連續次數：放 RTC 記憶體（深睡不清，冷開機歸 0）；超過門檻就不再把觸控設成喚醒源（boot_wake.h）。
RTC_DATA_ATTR uint8_t g_touch_spurious = 0;
// 睡前擴充器輸入暫存器的值（TCA9554 沒有鎖存，醒來時和它比才知道觸控 INT 動過沒有）；g_exio_baseline_valid＝0 表示沒有（冷開機）。
RTC_DATA_ATTR uint8_t g_exio_baseline = 0;
RTC_DATA_ATTR uint8_t g_exio_baseline_valid = 0;
constexpr uint32_t kNoiseSleepS = 300;  // 雜訊喚醒確認不到觸控、不連線直接睡回去時睡多久（和預設 check-in 間隔一樣）

// 傳輸選擇（BLE 為主、Wi-Fi 按需）：開機先等 central，沒人來才開 Wi-Fi。
static bool g_ble = false;
static uint16_t g_ble_max = 0;
static uint32_t g_ble_gen = 0;   // 這輪 session 用的是第幾條 BLE link（board::ble_link_gen）
static uint32_t g_ble_ok_gen = 0;    // 最近一次「session 真的開起來」的那條 link 世代（0＝還沒有；見 ble_retry.h）
static uint32_t g_ble_try_ms = 0;    // 這條 link 最近一次開始嘗試的時間
static uint32_t g_ble_used_gen = 0;  // 已經跑過 session 的最後一條 link 世代：同一條 link 第二輪起，開 session 前要先清殘餘 frame
static uint32_t g_cycle_no = 0;      // p_connect 的第幾次呼叫（每輪一次）
static uint32_t g_standby_cycle = 0; // 已經記過「這一輪結束」的輪次
static uint32_t g_cycle_end_ms = 0;  // 最近一輪結束（進入待命）的時間
static uint32_t g_fail_streak = 0;   // 連續幾輪沒有成功開起 session 並宣告（成功歸零）；喚醒間隔的退避用（ble_retry.h）
// 觸控喚醒：只認「完整放開之後的新按下」（touch_wake.h）。叫醒這一輪的那次接觸：螢幕關著就整段吃掉（只喚醒，
// board::touch_swallow_contact）；螢幕亮著就先收進 g_trb，等這一輪的連線好了由 p_touch 依序補給 app（touch_replay.h）。
static ew_touch_wake g_tw;
static ew_touch_replay g_trb;
static bool g_touch_wake_pending = false;  // 有一個新的按下在等喚醒間隔過去（不丟掉人按的那一下）
constexpr int kBleWaitMs = 8000;

// ---- USB 診斷（有線待命誤判拔掉，2026-11-19）：USB 消失後 console 輸出會被 IDF 丟掉（is_connected 為 false 時 vfs 直接略過），
// 所以「什麼時候掉的」當下印不出來。改記在 RTC 記憶體（深睡不會清，冷開機靠 magic 判斷是不是亂碼），
// 下一次開機第一行就印出來：上次最後一次看到 USB 的時間、掉的時間、當時螢幕關了多久、有沒有回來。
struct UsbNote {
  uint32_t magic;
  uint32_t alive_ms;      // 最後一次看到 SOF 的開機後毫秒
  uint32_t lost_ms;       // 看到 SOF 消失的開機後毫秒（0＝沒掉過）
  int32_t lost_off_age;   // 掉的當時螢幕關了多久（-1＝螢幕亮著）
  uint32_t back_ms;       // SOF 回來的開機後毫秒（0＝沒回來）
};
constexpr uint32_t kUsbNoteMagic = 0x55534231u;
RTC_NOINIT_ATTR UsbNote g_usb_note;
bool g_usb_lost = false;

void usb_note_report_previous() {
  if (g_usb_note.magic == kUsbNoteMagic) {
    ESP_LOGI(TAG, "previous boot usb: last SOF seen at %u ms, lost at %u ms (display off %d ms earlier, -1=display on), back at %u ms (0=never)",
             (unsigned)g_usb_note.alive_ms, (unsigned)g_usb_note.lost_ms, (int)g_usb_note.lost_off_age, (unsigned)g_usb_note.back_ms);
  }
  memset(&g_usb_note, 0, sizeof(g_usb_note));
  g_usb_note.magic = kUsbNoteMagic;
}

void usb_note_seen(bool present, uint32_t now_ms) {
  if (present) {
    g_usb_note.alive_ms = now_ms;
    if (g_usb_lost) {
      g_usb_lost = false;
      g_usb_note.back_ms = now_ms;
      ESP_LOGI(TAG, "usb SOF is back at %u ms (was lost at %u ms, display off %d ms at that time)", (unsigned)now_ms,
               (unsigned)g_usb_note.lost_ms, (int)g_usb_note.lost_off_age);
    }
  } else if (!g_usb_lost) {
    g_usb_lost = true;
    g_usb_note.lost_ms = now_ms;
    g_usb_note.lost_off_age = board::display_off_age_ms(now_ms);
    g_usb_note.back_ms = 0;
    ESP_LOGW(TAG, "usb SOF lost at %u ms, last seen at %u ms, display off %d ms (-1=on); is_connected=0", (unsigned)now_ms,
             (unsigned)g_usb_note.alive_ms, (int)g_usb_note.lost_off_age);
  }
}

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

uint32_t p_now(void *);
int p_wired_present(void *);  // 定義在後面（USB Serial/JTAG 連線判斷）；p_connect 要用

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
  ++g_cycle_no;  // 每輪一次（BLE 或 Wi-Fi 都算）：待命的輪次記帳（結束時間、失敗連續次數）要涵蓋定時 check-in 走 Wi-Fi 的那一輪
  // BLE 優先：central（host 的 bridge）已經連上並訂閱就走 BLE，Wi-Fi 完全不開。
  board::ble_ensure_adv();  // 每輪都確保有廣播（待命回來、suspend 恢復後也能被 bridge 找到）
  if (board::ble_wait_link(kBleWaitMs)) {
    g_ble = true;
    g_ble_gen = board::ble_link_gen();
    g_ble_try_ms = p_now(nullptr);
    // link 剛好時 ATT MTU 可能還沒交換完（只有 23 → 每幀 17 bytes）：最多等 1.5 秒讓它談完。
    uint16_t m = board::ble_max_frame();
    for (int w = 0; m <= 17u && w < 1500 && board::ble_connected(); w += 50) {
      vTaskDelay(pdMS_TO_TICKS(50));
      m = board::ble_max_frame();
    }
    g_ble_max = m != 0u ? m : 17u;  // 最小 ATT_MTU 23 一定有 17；再小就不合契約了
    // 同一條 link 的第二輪起：上一個 session 在 Hub／bridge 那頭的殘餘 frame 可能還在路上，先清掉（丟到安靜 120 ms 為止），
    // 否則晚到的 frame 落進這一輪的 HELLO_SENT，被當成協定錯誤 RESET（2026-11-19 真機）。新 link 不會有殘餘，不用等。
    int stale = 0;
    if (g_ble_used_gen == g_ble_gen) {
      stale = board::ble_flush_stale(120, 600);
    }
    g_ble_used_gen = g_ble_gen;
    ESP_LOGI(TAG, "ble link up, max frame %u, link #%u, %d stale frames dropped, rx refused so far %u", (unsigned)g_ble_max,
             (unsigned)g_ble_gen, stale, (unsigned)board::ble_rx_lost());
    return 0;
  }
  g_ble = false;
  // 沒人連：有插 USB 就繼續廣播（桌上供電，bridge 隨時可連，不用等開機那幾秒）；
  // 沒插 USB 才關廣播省電，之後走 Wi-Fi。
  if (!p_wired_present(nullptr)) {
    board::ble_shutdown();
  }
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

// display.backlight：範圍（spec.min_level 到 100）node_core 已檢查；亮度記在板子層的 RTC 變數，深睡醒來沿用。
int p_backlight_set(void *, int level) { return board::backlight_set_level(level) ? 0 : -1; }
int p_backlight_get(void *) { return board::backlight_level(); }
// display.backlight 的螢幕亮滅（契約 off／idle／state）：全在板子層（board_display）：關螢幕、閒置計時、亮滅的待發布 state。
int p_screen_off(void *) {
  board::display_off(board::ScreenWhy::Off);
  return board::display_is_on() ? -1 : 0;
}
int p_screen_wake(void *) {
  if (!board::display_is_on()) {
    board::display_on(board::ScreenWhy::App);  // app 要螢幕亮（緊急通知）；已經亮著就什麼都不做
  }
  return board::display_is_on() ? 0 : -1;
}
// 閒置關屏：app 要的秒數（0＝永不）記在這裡，實際交給面板計時的是 node_idle_effective_s 的結果——電池上永不封頂 300 秒（node_core.h）。
// 有沒有靠電池看 USB（和 node_core 判斷要不要待命是同一個依據）；USB 插上或拔掉時要重算，所以閒置檢查（idle_tick）每次都核對一次。
int32_t g_idle_req_s = -1;       // -1＝app 還沒設過：用面板的預設（60 秒，不受封頂影響）
uint32_t g_idle_applied_s = 0xffffffffu;

void apply_idle() {
  if (g_idle_req_s < 0) {
    return;
  }
  const uint32_t eff = node_idle_effective_s(static_cast<uint32_t>(g_idle_req_s), !p_wired_present(nullptr), NODE_BATTERY_IDLE_CAP_S);
  if (eff != g_idle_applied_s) {
    g_idle_applied_s = eff;
    board::display_set_idle(eff);
  }
}

void idle_tick(uint32_t now_ms) {
  apply_idle();
  board::display_idle_check(now_ms);
}

int p_screen_idle(void *, int seconds) {
  g_idle_req_s = seconds;
  g_idle_applied_s = 0xffffffffu;   // app 剛設的值一定要套一次（即使算出來和上次一樣）
  apply_idle();
  return 0;
}
int p_screen_is_on(void *) { return board::display_is_on() ? 1 : 0; }
int p_screen_poll(void *, int *on, int *why) {
  bool b = false;
  board::ScreenWhy w = board::ScreenWhy::Boot;
  if (!board::display_state_poll(&b, &w)) {
    return 0;
  }
  *on = b ? 1 : 0;
  *why = static_cast<int>(w);  // 數字和契約的 ScreenWhy 同順序（board_display.hpp）
  return 1;
}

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
    board::display_on(board::ScreenWhy::Button);  // 關著的螢幕按 BOOT 也亮（已經亮著就什麼都不做）
    return 3;
  }
  return 0;
}

int p_touch(void *, int *kind, int *x, int *y) {
  idle_tick(p_now(nullptr));  // 一輪進行中也要顧閒置關屏（待命中的檢查在 p_wired_wait）
  if (ew_trb_pop(&g_trb, kind, x, y)) {  // 螢幕亮著時叫醒這一輪的那次接觸：待命中收下的事件先依序補給 app（已經記進 g_tw，不重複記）
    return 1;
  }
  bool swallowed = false;
  if (!board::touch_poll(kind, x, y, &swallowed)) {
    return 0;
  }
  S.touch_seen = true;
  board::display_mark_activity();
  (void)ew_tw_event(&g_tw, *kind, p_now(nullptr));  // 跑一輪的過程中也要記：結束時手指還壓著或在抖，就還沒放開
  if (*kind == 2 && !board::display_is_on()) {
    // 一輪進行中螢幕是關著的（閒置到時、或 app 叫它關）：這一下只叫醒，整段接觸（move、up、tap）都不送給 app
    board::display_on(board::ScreenWhy::Touch);
    board::touch_swallow_contact();
    return 0;
  }
  return swallowed ? 0 : 1;  // 叫醒這一輪的那次接觸被吃掉：它的 up 只記進上面的追蹤，不送給 app
}

// 睡到某時：先關螢幕（省電，面板留著亮就是白耗）：BL_EN 關＋DISPOFF。TCA9554 在 ESP 深睡時仍有電，BL_EN 的輸出狀態會保留，
// 所以睡前關掉就整段睡眠都是暗的，不需要 GPIO hold；醒來後 display_init 在面板完全起來之前不會打開 BL_EN。
// 再鎖喚醒腳的 RTC 上拉，最後深睡。喚醒源：定時、BOOT（GPIO0）、觸控（EXIO_INT＝GPIO8，見下）。
// RTC 上拉不鎖的話，GPIO0 睡著會浮空，ext1 一直看到喚醒條件，板子會開關機循環把電池耗光（電子紙踩過的坑）。
// 觸控喚醒同一個坑更容易踩：TCA9554 的 INT 要讀過輸入暫存器才放開，沒放開就設成喚醒源會一睡下去就被叫醒。
// 所以睡前一定先 exio_int_clear（最多讀 EW_EXIO_CLEAR_TRIES 次、確認 GPIO8 回高），放不開就只留 BOOT 和定時（log 說明）；
// 連續幾次觸控喚醒整段沒有真的觸控（INT 被 IMU／RTC 的中斷腳吵醒）也一樣只留 BOOT 和定時，直到下一次定時或 BOOT 喚醒。
// 觸控晶片（AXS15231B）在這裡不進睡眠（只送 DISPOFF），INT 照常工作，所以不用另外設監控模式；這是「INT 在深睡期間還會動」的假設，
// 沒有在真機驗證過：驗證不過（碰了沒醒）時唯一的退路就是只靠 BOOT，上面這條判斷已經是退路的開關。
void p_sleep(void *, uint32_t seconds) {
  ESP_LOGI(TAG, "sleeping %u s", static_cast<unsigned>(seconds));
  board::display_off(board::ScreenWhy::Off);
  board::backlight_off();  // display_off 在螢幕已關時不動作，所以這裡無條件再關一次 BL_EN
  g_touch_spurious = static_cast<uint8_t>(ew_touch_spurious_next(g_touch_spurious, S.plan.touch_wake, S.touch_seen));
  uint64_t wake_mask = 1ULL << GPIO_NUM_0;
  uint32_t exio_bits = 0xffffffffu;
  const bool exio_armed = ew_exio_arm(board::expander_ready(), board::exio_int_clear(EW_EXIO_CLEAR_TRIES, &exio_bits), g_touch_spurious);
  if (exio_bits != 0xffffffffu) {
    g_exio_baseline = static_cast<uint8_t>(exio_bits & 0xffu);  // 下次醒來比較用的基準
    g_exio_baseline_valid = 1;
  } else {
    g_exio_baseline_valid = 0;
  }
  if (exio_armed) {
    wake_mask |= 1ULL << board::kExioIntGpio;
  }
  rtc_gpio_pullup_en(GPIO_NUM_0);
  rtc_gpio_pulldown_dis(GPIO_NUM_0);
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
  esp_sleep_enable_ext1_wakeup_io(wake_mask, ESP_EXT1_WAKEUP_ANY_LOW);
  if (exio_armed) {
    rtc_gpio_pullup_en(static_cast<gpio_num_t>(board::kExioIntGpio));  // 開汲極的 INT：睡著時靠 RTC 上拉回高
    rtc_gpio_pulldown_dis(static_cast<gpio_num_t>(board::kExioIntGpio));
  }
  ESP_LOGI(TAG, "wake sources: timer %u s, BOOT%s%s", static_cast<unsigned>(seconds), exio_armed ? ", touch" : "",
           exio_armed ? "" : " (touch wake not armed: INT stuck low, noisy, or no expander)");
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
      vTaskDelay(pdMS_TO_TICKS(timeout_ms));  // 要等滿這一段：螢幕待命的迴圈一直呼叫這裡，立刻返回會空轉到看門狗
      return 0;  // 讀不到序列：照逾時處理，核心會再判斷 USB 在不在
    }
    driver_ready = true;
  }
  // 每一輪只在進入待命的第一次呼叫記一次：這一輪什麼時候結束、成功還是失敗（喚醒間隔的退避，見 ble_retry.h）。
  if (g_standby_cycle != g_cycle_no) {
    g_standby_cycle = g_cycle_no;
    g_cycle_end_ms = p_now(nullptr);
    g_fail_streak = g_node.result.connected ? 0u : g_fail_streak + 1u;
    g_touch_wake_pending = false;  // 上一輪裡的觸控已經由 node_core 處理過
    ew_trb_clear(&g_trb);          // 上一輪沒補完的也不再補
  }
  const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
  while (esp_timer_get_time() < deadline) {
    // USB 消失（SOF 停了：host 把閒置序列埠 suspend、或真的拔線）時「不要立刻回 -1」：node_core 的 5 分鐘寬限
    // 假設每次呼叫會等滿 timeout_ms；這裡一回 -1 就不等，寬限在幾毫秒內耗盡，板子馬上深睡（2026-11-19 真機：
    // 關螢幕後 USB 暫時沒了，板子就睡掉、USB 跟著消失）。照常等滿這一段，期間 BOOT／觸控／BLE 的喚醒還是要處理，
    // 結束時再回報「USB 還在不在」。
    usb_note_seen(usb_serial_jtag_is_connected(), p_now(nullptr));
    // 閒置檢查：超過兩分鐘沒動靜就關螢幕（不斷 Hub、不睡覺）。
    idle_tick(p_now(nullptr));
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
          board::display_on(board::ScreenWhy::Button);  // 主機從序列叫醒：和按 BOOT 一樣是「外部要你醒」，螢幕亮起
          return 1;
        }
      }
    }
    if (g_ble && !board::ble_connected()) {
      g_ble = false;  // 這輪用的 BLE link 斷了：廣播會自己重開（lcd_ble），等 bridge 再連上
    }
    // 這輪 BLE session 開起來了（node_cycle_once 在進待命前已把結果寫進 g_node.result）：記下是哪條 link，之後不再為它重試。
    if (g_ble && g_node.result.connected) {
      g_ble_ok_gen = g_ble_gen;
    }
    // 待命中該不該為 BLE 再跑一輪（判斷在 ble_retry.h）：新 link（bridge 剛連上；或舊的斷了、重連快過上一輪收尾，
    // 只看 g_ble 不夠，2026-11-19 真機），或這條 link 還沒成功開過 session（開機第一輪 HELLO 時 bridge 還在退避；
    // 「已訂閱」≠「bridge 準備好」，BlueZ 重寫同值 CCCD 不會再有 SUBSCRIBE 事件）→ 每 10 秒補一輪。
    const bool new_link = !(g_ble && board::ble_link_gen() == g_ble_gen);
    const bool wake_ok = ew_wake_allowed(p_now(nullptr), g_cycle_end_ms, g_fail_streak, new_link ? 1 : 0);
    if (wake_ok && ble_standby_wake_due(board::ble_link_ready() ? 1 : 0, new_link ? 0 : 1, board::ble_link_gen(),
                                        g_ble_ok_gen, g_ble_try_ms, p_now(nullptr))) {
      return 1;
    }
    if (board::boot_pressed()) {
      btn = true;
    } else if (btn) {
      btn = false;
      board::display_on(board::ScreenWhy::Button);
      return 1;  // 待命中按一下 BOOT 也喚醒（B 段確認鍵存在）
    }
    int kind = 0, x = 0, y = 0;
    bool swallowed = false;
    if (board::touch_poll(&kind, &x, &y, &swallowed)) {
      S.touch_seen = true;
      board::display_mark_activity();
      // 只有「完整放開之後的新按下」叫醒；放開（up）不叫醒、壓著不放或一直抖也不叫醒（touch_wake.h）
      const bool fresh = ew_tw_event(&g_tw, kind, p_now(nullptr)) != 0;
      if (kind == 2 && fresh) {
        const bool was_on = board::display_is_on();  // 叫醒前螢幕亮不亮：關著＝只喚醒，亮著＝這次接觸要交給 app
        board::display_on(board::ScreenWhy::Touch);  // 碰一下就回來：先亮屏，再跑一輪讓 app 決定畫面
        if (was_on) {
          ew_trb_begin(&g_trb);
        } else {
          board::touch_swallow_contact();  // 整段吃掉（不會按到鍵）；它的 up 照樣進 g_tw 讓它知道已放開
        }
        g_touch_wake_pending = true;
      } else if (kind == 2) {
        // 待命中讀到、但不是叫醒的那一下的 down（一秒內的重按、抖動）：沒人收它，要整段吃掉；不然一輪在它結束前開起來，
        // p_touch 會把它的 up、tap 交給 app，而 app 從沒收到它的 down。
        board::touch_swallow_contact();
      }
      if (!swallowed) {
        ew_trb_feed(&g_trb, kind, x, y);  // 只在收叫醒那次接觸時才會留下（含它的 down）
      }
    }
    if (g_touch_wake_pending && ew_wake_allowed(p_now(nullptr), g_cycle_end_ms, g_fail_streak, 0)) {
      g_touch_wake_pending = false;  // 間隔還沒到的話留著，到了再叫醒（不丟掉人按的那一下）
      return 1;
    }
  }
  return usb_serial_jtag_is_connected() ? 0 : -1;  // 等滿了：USB 還在回 0（逾時），已經沒了回 -1（node_core 另外算 5 分鐘寬限）
}

// 這次開機的醒來規則（存進 S.plan），回傳節點的醒來原因。要看「重開原因是不是深睡喚醒」才採信 esp_sleep_get_wakeup_cause()
// （軟重開之後它還留著上一次的原因，見 boot_wake.h）。
int wake_reason() {
  int cause = EW_CAUSE_OTHER;
  switch (esp_sleep_get_wakeup_cause()) {
    case ESP_SLEEP_WAKEUP_UNDEFINED:
      cause = EW_CAUSE_UNDEFINED;
      break;
    case ESP_SLEEP_WAKEUP_TIMER:
      cause = EW_CAUSE_TIMER;
      break;
    case ESP_SLEEP_WAKEUP_EXT1:
      cause = EW_CAUSE_EXT1;
      break;
    case ESP_SLEEP_WAKEUP_GPIO:
      cause = EW_CAUSE_GPIO;
      break;
    default:
      break;
  }
  const bool from_deep_sleep = esp_reset_reason() == ESP_RST_DEEPSLEEP;
  S.plan = ew_boot_plan_for(cause, from_deep_sleep ? 1 : 0, esp_reset_reason() == ESP_RST_POWERON ? 1 : 0,
                            from_deep_sleep ? esp_sleep_get_ext1_wakeup_status() : 0u);
  return S.plan.node_wake;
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
  ew_compat_init();   // 先於任何 log：遠端 log 緩衝掛上 ESP_LOG，並報告 OTA 分區（兼容層→Molt）
  usb_note_report_previous();   // 上次開機最後看到的 USB 狀態（見 UsbNote）
  board::buttons_init();
  S.wake = wake_reason();
  if (safe_mode_requested()) {
    safe_mode();
  }
  // 系統 I2C（47/48，I2C_NUM_0）和 TCA9554：面板重置（EXIO5）、背光（EXIO1）、電池鎖存（EXIO6）都在它上面，所以最先起。
  // 失敗不擋開機：顯示會停用，BLE 與節點照跑。
  if (!board::i2c_init() || !board::expander_init()) {
    ESP_LOGE(TAG, "system i2c / tca9554 failed: no display, no backlight");
  } else {
    // 電池鎖存：SYS_EN（EXIO6）一定要在擴充器就緒後立刻拉高，在任何慢的事情之前。
    // PWR 只在實體按住時把電池接到系統電源；韌體要在手指離開前接手，否則只靠電池的板子一放開就斷電。
    // 這是 owner 的 repo（edgeweave-labs/esp32-s3-touch-lcd-3.49 app_main）在真機上量到的：沒有這一寫，板子只在按住 PWR 時活著；
    // 有了它，按一下放開就持續運作。V2 官方出貨韌體（11_FactoryProgram）沒有驅動 SYS_EN（維持輸入），所以只靠 USB 供電時看不出來。
    // 只有 SYS_EN 是在開機輸出遮罩（BL_EN、LCD_RST）之外額外接手的；NS_MODE（EXIO7，喇叭功放）不驅動。
    // 沒有關機路徑：韌體不會把 SYS_EN 拉低，靠電池時板子不會自己斷電。
    if (board::expander_set_output(board::kExioSysEn) && board::expander_set(board::kExioSysEn, true)) {
      ESP_LOGI(TAG, "SYS_EN held");
    } else {
      ESP_LOGE(TAG, "cannot hold SYS_EN: on battery this boot dies when PWR is released");
    }
    board::i2c_scan_system();
    if (S.plan.touch_wake) {  // 最早讀一次擴充器輸入（顯示初始化之前）：看觸控 INT 還在不在、有沒有動過
      uint32_t bits = 0;
      if (board::expander_read_inputs(&bits)) {
        S.early_touch = ew_touch_early(bits, g_exio_baseline, g_exio_baseline_valid) != 0;
        ESP_LOGI(TAG, "touch wake: expander inputs 0x%02x (baseline %s0x%02x), early evidence %d", static_cast<unsigned>(bits & 0xffu),
                 g_exio_baseline_valid ? "" : "none ", static_cast<unsigned>(g_exio_baseline), S.early_touch ? 1 : 0);
      }
    }
  }
  esp_err_t e = nvs_flash_init();
  if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    nvs_flash_erase();
    nvs_flash_init();
  }
  // 有線待命的 USB 判斷靠 IDF 連線監控（讀 SOF 原始狀態位，每 tick 清一次）。
  // 注意：千萬不要開 SOF 中斷 mask——IDF 自己的 ISR 不清 SOF，會變成 1kHz 中斷風暴，
  // CPU0 一直卡在 ISR 裡，最後 interrupt wdt panic（真機已驗證會炸）。
  // 觸控喚醒先暗著開機（確認真的碰到才亮），不亮的那一種「滅」的原因是 idle（和定時喚醒一樣）。
  const bool lit_now = S.plan.screen_on != 0 && !S.plan.touch_wake;
  if (!board::display_init(lit_now, static_cast<board::ScreenWhy>(lit_now ? S.plan.why : EW_WHY_IDLE), S.plan.test_pattern != 0)) {
    ESP_LOGE(TAG, "display init failed");
  }
  ESP_LOGI(TAG, "boot: esp reset reason %d (5=deep sleep), wake cause %d, node wake %d, screen %s, why %d%s", static_cast<int>(esp_reset_reason()),
           static_cast<int>(esp_sleep_get_wakeup_cause()), S.plan.node_wake,
           S.plan.screen_on ? "on" : "dark", S.plan.why, S.plan.touch_wake ? " (touch wake)" : "");
  // 開機診斷（只跑一次、只讀、幾十毫秒）：觸控匯流排（17/18）的兩個方向各掃一遍，一行一組（清單在 boards/*.toml 的 [[i2c_scan]]）。
  // 系統匯流排（47/48）已在上面用常駐的那條掃過（i2c_scan_system）。掃完觸控匯流排就釋放，下面 touch_init 再照正式設定建它。
  {
    static const board::I2cPair kScan[] = EDGEWEAVE_I2C_SCAN_LIST;
    board::i2c_scan(kScan, EDGEWEAVE_I2C_SCAN_COUNT);
  }
  if (!board::touch_init()) {
    ESP_LOGW(TAG, "touch init failed (display still works)");
  }
  if (S.plan.touch_wake) {
    // 觸控喚醒的真假：開機最早的擴充器讀值有證據，或最多 EW_TOUCH_CONFIRM_MS 內晶片回報過接觸，才算碰到。
    // 雜訊（IMU／RTC 的中斷腳、電氣雜訊）不亮背光、不連線，直接睡回去，睡前算進雜訊連續次數（p_sleep）。
    bool contact = S.early_touch;
    const uint32_t t0 = p_now(nullptr);
    while (!contact && p_now(nullptr) - t0 < EW_TOUCH_CONFIRM_MS) {
      contact = board::touch_contact_now();
      if (!contact) {
        vTaskDelay(pdMS_TO_TICKS(20));
      }
    }
    if (ew_touch_confirmed(S.early_touch ? 1 : 0, contact ? 1 : 0)) {
      S.touch_seen = true;
      board::display_on(board::ScreenWhy::Touch);  // 面板已經起來，現在才亮：why＝touch，之後馬上開一輪
      if (S.plan.swallow_contact) {
        board::touch_arm_wake_swallow();           // 叫醒的那次接觸（手指多半還壓著）只喚醒、不交給 app
      }
    } else {
      ESP_LOGI(TAG, "touch wake without a touch (noise): staying dark, back to sleep");
      p_sleep(nullptr, kNoiseSleepS);
    }
  }
  board::battery_init();
  if (!board::ble_init()) {
    ESP_LOGW(TAG, "ble init failed; Wi-Fi only");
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
  cfg.battery_mode = 1;  // 沒有 USB 時螢幕亮著就不收尾、不深睡（owner 裁示 R10）；永不的閒置在電池上封頂 NODE_BATTERY_IDLE_CAP_S
  cfg.fw_version = EW_FW_VERSION;
  cfg.touch_calibration = 1;  // p_touch 給的是晶片的原始座標：node_core 套用 NVS 裡的校準（沒存過＝v0.1.9 的映射）再發布，並提供 calibration_get／set／reset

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
  plat.backlight_set = p_backlight_set;
  plat.backlight_get = p_backlight_get;
  plat.screen_off = p_screen_off;
  plat.screen_idle = p_screen_idle;
  plat.screen_poll = p_screen_poll;
  plat.screen_wake = p_screen_wake;
  plat.screen_is_on = p_screen_is_on;
  plat.poll_button = p_button;
  plat.poll_touch = p_touch;
  plat.transport_max_frame = p_max_frame;
  plat.deep_sleep = p_sleep;
  plat.log = p_log;
  plat.wired_present = p_wired_present;
  plat.wired_wait = p_wired_wait;
  ew_compat_attach(&plat);  // OTA、遠端重開機、遠端 log：全在兼容層（接 Molt），板子層不碰

  if (node_init(&g_node, &cfg, &plat, g_fb, EDGEWEAVE_FB_BYTES) != 0) {
    ESP_LOGE(TAG, "node_init failed");
    p_sleep(nullptr, 3600);
  }
  for (;;) {
    if (node_run_cycle(&g_node) != 0) {
      break;
    }
    if (!g_node.wired_again) {
      break;  // 深睡不會返回；會到這裡就是平台模擬或出錯，睡一般的間隔再試
    }
    g_node.wired_again = 0;  // 有線喚醒：同一開機再跑一輪（不斷線、不重開機）
  }
  p_sleep(nullptr, 900);
}
