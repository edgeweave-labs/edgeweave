// EdgeWeave 節點韌體：ESP-IDF 平台層（Metalio E-Ink 4，3.97 吋單色電子紙，場景直向 480×800）。
//
// 這裡只有「平台相關」的事：Wi-Fi、lwIP socket、面板、NVS、電量、按鍵與觸控。節點的行為（BorrowLink、認證、能力宣告、RPC、display.scene）
// 全在 firmware/node_core（可攜 C），和 Linux 版（firmware/host）是同一份原始碼。腳位、面板序列、觸控、電源全在板子層 components/metalio_board。
//
// 互動型的節點：開機 → 上電序列 → 面板／觸控／按鍵 → 連 Wi-Fi 與 Hub → node_run_cycle。
// 照 lcd349 的「電池模式」用法：螢幕一直亮著（screen_is_on 恆為 1），node_core 不收尾這一輪、不深睡，連線一直開著；連線斷了就每 30 秒重連。
// 待機與睡眠（light sleep、深睡）不在這裡：電源迴圈 power_main.cpp 擁有它們，docs/design/metalio-power.md。
//
// 上機要驗的事見 components/metalio_board/SOURCE.md「還沒在真機驗過」與 .agents/skills/board-bringup/boards/metalio-e-ink4.md。
// 不要把 Wi-Fi 密碼、金鑰、流量卡資訊（ICCID／IMSI／IMEI）寫進 log。
#include <cerrno>
#include <cstdio>
#include <cstring>

#include "board_display.hpp"
#include "board_keys.hpp"
#include "board_power.hpp"
#include "board_touch.hpp"
#include "clock_main.h"   /* RTC＋SNTP 時鐘（sys.clock） */
#include "core_lock.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "metalio_logic.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"

#include <cstddef>
#include <new>

#include "edgeweave_config.h" /* Wi-Fi、Hub 位址、節點名稱與金鑰：bin/weave device build 產生，不在 repo 裡 */
#include "drill_main.h"
#include "ew_compat.h"
#include "fbstore.h"
#include "power_main.h"   /* 電源迴圈：待機、light sleep、電源鍵關機 */
#include "rt_selftest.h" /* 裝置端 Lua runtime 的開機自我測試（EW_RT_SELFTEST） */
#if !CONFIG_EW_RESCUE_IMAGE
#include "system_main.h" /* 系統層（app host、前景 app、按鍵路由）與板子的接線；救援映像不帶 */
#endif

extern "C" {
#include "node_core.h"
#if !CONFIG_EW_RESCUE_IMAGE /* 救援映像不帶字型與 runtime */
#include "font_card.h" /* 開機測試圖的離線中文（16／28 px 與大數字） */
#endif
#include "weave_contract.h" /* WEAVE_ELEM_*（測試圖用場景渲染器畫） */
}
#include "board_metalio.h" /* 由 firmware/tools/gen_board.py 從 boards/metalio-e-ink4.toml 產生 */
#if !CONFIG_EW_RESCUE_IMAGE
#include "panic_main.h"   /* 上一次當機的摘要：開機第一件事寫進遠端 log（Hub 讀走，weave device health 顯示） */
#endif
#if CONFIG_EW_RESCUE_IMAGE
extern "C" {
#include "rescue_main.h" /* factory 救援映像：只宣告 screen／sleep／fw／log，畫面是「救援模式」；見 rescue_main.h */
}
#endif
#if CONFIG_EW_EPD_BENCH && !CONFIG_EW_RESCUE_IMAGE
#include "epd_bench.h" /* 電子紙刷新量測（docs/metalio-epd-bench.md）：只在 Kconfig EW_EPD_BENCH 打開時編進來 */
#endif
#if CONFIG_EW_M0_BENCH
extern "C" {
#include "m0_bench.h" /* 排版試驗（SPEC-METALIO §11-2）：只在 Kconfig EW_M0_BENCH 打開時編進來 */
}
#endif

static const char *TAG = "edgeweave";

namespace {

constexpr int kWifiTimeoutMs = 15000;
constexpr int kConnectTimeoutMs = 5000;
constexpr uint32_t kReconnectS = 30;  // 連線斷了或連不上：node_core 的「螢幕待命」每隔這麼久自己再連一次（不低於 min_sleep_s）
constexpr uint8_t kNodeKey[] = EW_NODE_KEY_BYTES;
constexpr int kGotIp = BIT0;

uint8_t *g_fb = nullptr;  // PSRAM：width*height bytes 的畫面，後面多一段給核心存檔時打包用（node_fb_needed）
node *g_node = nullptr;   // PSRAM：接收緩衝 128 KiB 在裡面（node_limits.h），DRAM 放不下

struct State {
  int fd = -1;
  bool wifi_inited = false;
  EventGroupHandle_t events = nullptr;
  SemaphoreHandle_t nudge = nullptr;   // 電源迴圈醒來後給一次：p_sleep 的等待立刻結束，核心馬上重連
} S;

// ---- 宣告的能力：周邊缺席就不宣告（觸控 IC 讀不到、沒有擴充器、沒有電量計）。照 toml 複製一份、拿掉缺席的，核心拿這一份。
node_cap_desc g_caps[sizeof(EDGEWEAVE_CAPS) / sizeof(EDGEWEAVE_CAPS[0])];
node_board g_board;
int g_key_decl[ML_KEY_COUNT];  // 固定按鍵索引（ML_KEYIDX_*）→ 核心看到的第幾顆 input.button（依宣告順序）；-1＝沒有宣告

struct KeyId {
  const char *id;
  int idx;
};
constexpr KeyId kKeyIds[] = {{"home", ML_KEYIDX_LEFT}, {"prev", ML_KEYIDX_MIDDLE}, {"next", ML_KEYIDX_RIGHT},
                             {"vol_up", ML_KEYIDX_VOL_UP}, {"vol_down", ML_KEYIDX_VOL_DOWN}, {"side", ML_KEYIDX_SIDE}};

bool cap_present(const char *id) {
  if (!strcmp(id, "touch") || !strcmp(id, "home") || !strcmp(id, "prev") || !strcmp(id, "next")) {
    return board::touch_present();  // 虛擬鍵來自觸控晶片
  }
  if (!strcmp(id, "vol_up") || !strcmp(id, "vol_down")) {
    return board::expander_present();  // 音量鍵在 TCA9555
  }
  if (!strcmp(id, "battery")) {
    return board::gauge_present();
  }
  return true;
}

void build_board() {
  g_board = EDGEWEAVE_BOARD;
  for (int i = 0; i < ML_KEY_COUNT; ++i) {
    g_key_decl[i] = -1;
  }
  unsigned n = 0;
  int buttons = 0;
  for (unsigned i = 0; i < EDGEWEAVE_BOARD.ncaps; ++i) {
    const node_cap_desc &c = EDGEWEAVE_CAPS[i];
#if CONFIG_EW_RESCUE_IMAGE
    if (!rescue_cap_wanted(c.id)) {
      continue;  // 救援映像不宣告觸控、按鍵、電量：救援用不到，也不讓它們出問題影響救援
    }
#endif
    if (!cap_present(c.id)) {
      ESP_LOGW(TAG, "capability '%s' not declared: its hardware did not answer at boot", c.id);
      continue;
    }
    if (!strcmp(c.kind, "input.button")) {
      for (const KeyId &k : kKeyIds) {
        if (!strcmp(k.id, c.id)) {
          g_key_decl[k.idx] = buttons;
        }
      }
      ++buttons;
    }
    g_caps[n++] = c;
  }
  g_board.caps = g_caps;
  g_board.ncaps = n;
}

// ---- Wi-Fi（常駐連線：斷了就自己重連；node 的每一輪只確認有 IP）

void wifi_event(void *, esp_event_base_t base, int32_t id, void *) {
  if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
    esp_wifi_connect();
  } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
    xEventGroupClearBits(S.events, kGotIp);
#if !CONFIG_EW_RESCUE_IMAGE
    system_wifi_changed(0);  // 狀態列與首頁「本機」小格馬上改成「沒有 Wi-Fi」
    if (power_main_radio_off()) {
      return;  // 電源迴圈故意停的 Wi-Fi（睡前、碰螢幕叫醒還沒解鎖）：不重連；開的時候由 STA_START 重連
    }
#endif
    esp_wifi_connect();
  } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
    xEventGroupSetBits(S.events, kGotIp);
#if !CONFIG_EW_RESCUE_IMAGE
    system_wifi_changed(1);  // 開機或醒來後 Wi-Fi 一拿到 IP，首頁不用等每分鐘的計時器
#endif
  }
}

bool wifi_up() {
  if (!S.wifi_inited) {
    S.events = xEventGroupCreate();
    if (S.events == nullptr || esp_netif_init() != ESP_OK || esp_event_loop_create_default() != ESP_OK) {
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
    if (esp_wifi_start() != ESP_OK) {
      return false;
    }
    esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
    S.wifi_inited = true;
  }
  EventBits_t bits = xEventGroupWaitBits(S.events, kGotIp, pdFALSE, pdFALSE, pdMS_TO_TICKS(kWifiTimeoutMs));
  return (bits & kGotIp) != 0;
}

// ---- 平台函式表

#if CONFIG_EW_RESCUE_IMAGE
void rescue_note_ip();
#endif

int p_connect(void *) {
  if (!wifi_up()) {
    ESP_LOGW(TAG, "wi-fi is not up");
    return -1;
  }
#if CONFIG_EW_RESCUE_IMAGE
  rescue_note_ip();  // 救援畫面上的 IP（只畫一次）
#endif
  struct addrinfo hints = {};
  struct addrinfo *res = nullptr;
  char service[8];
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_STREAM;
  snprintf(service, sizeof(service), "%d", EW_HUB_PORT);
  if (getaddrinfo(EW_HUB_HOST, service, &hints, &res) != 0 || res == nullptr) {
    ESP_LOGW(TAG, "cannot resolve the hub address");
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
    return -1;
  }
  S.fd = fd;
#if !CONFIG_EW_RESCUE_IMAGE
  system_hub_changed(1);  // 向 Hub 借來的能力：回來時 app 收到 found
#endif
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
#if !CONFIG_EW_RESCUE_IMAGE
    system_hub_changed(0);  // 斷線：向 Hub 借來的能力會收到 lost，呼叫回「離線」，app 不當機
#endif
  }
  // Wi-Fi 常駐，不在這裡關
}

uint32_t p_now(void *) { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

int p_random(void *, void *buf, size_t n) {
  esp_fill_random(buf, n);
  return 0;
}

// framebuffer（palette 索引，每像素 1 byte，直向 480×800）→ 面板：旋轉、1 bpp 打包、送出全在板子層。會阻塞到刷新完成。
// 核心決定整頁還是局部（node_refresh_decide）；板子照做，面板沒回應就回 -1（核心記成失敗，下一次一定整頁）。
int p_present_ex(void *, const uint8_t *fb, int w, int h, const node_present *info) {
  board::Present p;
  p.partial = info->partial != 0;
  p.x = info->rect.x;
  p.y = info->rect.y;
  p.w = info->rect.w;
  p.h = info->rect.h;
  p.ghost = info->ghost;
  p.owner = board::kOwnerNode;  // 核心的局部外框是拿它存檔的上一張比出來的：只有上一次也是核心送的才信（見 Present.owner）
  p.fast = info->fast != 0;  // 核心判斷這次整頁是清殘影（板子 toml 的 clean_fast）：用快速整頁
  return board::display_present(fb, w, h, g_board.scene.palette, g_board.scene.palette_count, &p);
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
  if (which != NODE_SENSOR_BATTERY_MV && which != NODE_SENSOR_BATTERY) {
    return -1;  // 沒有溫濕度
  }
  const uint32_t mv = board::battery_millivolts();
  if (mv == 0) {
    return -1;
  }
  *v = which == NODE_SENSOR_BATTERY_MV ? static_cast<double>(mv) : static_cast<double>(ml_bq27220_soc(static_cast<uint16_t>(mv)));
  return 0;
}

// light sleep 前，電源迴圈請平台層把到 Hub 的連線關掉（power_main.h）：核心看到連線結束，在睡前就收尾這一輪，醒來後第一個等待就重連。
__attribute__((unused)) void drop_hub_link() {   // 救援映像沒有電源迴圈，不會用到
  const int fd = S.fd;
  if (fd >= 0) {
    shutdown(fd, SHUT_RDWR);
  }
}

int p_wake(void *) { return NODE_WAKE_FIRST_BOOT; }  // 螢幕一直亮著、node_core 不深睡：每次進 node_run_cycle 都當第一次（深睡醒來的原因由電源迴圈記，boot_info 回報）

// 按鍵：板子層用固定索引（ML_KEYIDX_*），核心要的是宣告順序的第幾顆；沒宣告的（周邊缺席）丟掉。
int p_key(void *, int *key, int *code) {
  int k = 0, c = 0;
  while (board::keys_poll(&k, &c)) {
    if (k >= 0 && k < ML_KEY_COUNT && g_key_decl[k] >= 0) {
      *key = g_key_decl[k];
      *code = c;
      return 1;
    }
  }
  return 0;
}

int p_touch(void *, int *kind, int *x, int *y) { return board::touch_poll(kind, x, y) ? 1 : 0; }

#if !CONFIG_EW_RESCUE_IMAGE
// 主映像：按鍵與觸控先給系統層（輸入 task 取走板子的事件）；只有前景是「遠端 app」時才由系統層轉給 node_core，發給 Hub。
int p_key_remote(void *, int *key, int *code) {
  int bk = 0, c = 0;
  while (system_poll_remote_key(&bk, &c)) {
    if (bk >= 0 && bk < ML_KEY_COUNT && g_key_decl[bk] >= 0) {
      *key = g_key_decl[bk];
      *code = c;
      return 1;
    }
  }
  return 0;
}
int p_touch_remote(void *, int *kind, int *x, int *y) { return system_poll_remote_touch(kind, x, y); }
#endif

int p_screen_is_on(void *) { return 1; }  // 螢幕一直亮：核心不收尾、不深睡（待機與睡眠由電源迴圈管）

// 沒有深睡：核心走到這裡（沒有連線也沒人理我）就在原地等一下再讓核心重跑一輪。
// 等待用信號量而不是 vTaskDelay：light sleep 時 FreeRTOS 的 tick 不前進（IDF 只在自動 light sleep 的 vApplicationSleep 裡補 tick），
// 醒來之後 vTaskDelay 還會把睡前剩下的 30 秒等完才重連；電源迴圈醒來後給一次信號量，核心就馬上重連（SOURCE.md 偏差 47）。
void p_sleep(void *, uint32_t seconds) {
  const uint32_t s = seconds < kReconnectS ? seconds : kReconnectS;
  ESP_LOGI(TAG, "no deep sleep on this board (wave 1): waiting %u s before the next round", static_cast<unsigned>(s));
  if (S.nudge != nullptr) {
    xSemaphoreTake(S.nudge, pdMS_TO_TICKS(s * 1000u));
  } else {
    vTaskDelay(pdMS_TO_TICKS(s * 1000u));
  }
}

#if !CONFIG_EW_RESCUE_IMAGE
void nudge_reconnect() {
  if (S.nudge != nullptr) {
    xSemaphoreGive(S.nudge);
  }
}
int p_power_record(void *, node_power_record *out) {
  power_main_record(out);
  return 0;
}
#else
void nudge_reconnect() {}
#endif

// 螢幕待命（連線斷了、連不上）時核心每 250 ms 呼叫一次：等 timeout_ms；回 0＝逾時（核心自己算 check-in 時間，到了就重連）。
int p_wired_wait(void *, int timeout_ms) {
  vTaskDelay(pdMS_TO_TICKS(timeout_ms));
  return 0;
}

void p_log(void *, const char *line) { ESP_LOGI(TAG, "%s", line); }

#if CONFIG_EW_RESCUE_IMAGE
// 救援畫面（rescue_main.c 畫進 framebuffer，這裡整頁刷一次）。ip 為 nullptr＝還沒有 IP。
void show_rescue(const char *ip) {
  const int rc = rescue_render(&g_board.scene, g_fb, static_cast<size_t>(g_board.scene.width) * static_cast<size_t>(g_board.scene.height), EW_FW_VERSION,
                               EW_NODE_NAME, ip);
  if (rc != 0) {
    ESP_LOGW(TAG, "rescue screen rejected by the scene renderer (code %d)", rc);
    return;
  }
  board::Present p;
  p.w = g_board.scene.width;
  p.h = g_board.scene.height;
  board::display_present(g_fb, p.w, p.h, g_board.scene.palette, g_board.scene.palette_count, &p);
}

// Wi-Fi 拿到 IP 之後把它畫上去（只畫一次；之後 IP 變了不重畫，要看新的重開機）。
void rescue_note_ip() {
  static bool shown = false;
  esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
  esp_netif_ip_info_t info;
  if (shown || sta == nullptr || esp_netif_get_ip_info(sta, &info) != ESP_OK) {
    return;
  }
  shown = true;
  char ip[16];
  snprintf(ip, sizeof(ip), IPSTR, IP2STR(&info.ip));
  show_rescue(ip);
}
#endif

#if CONFIG_METALIO_BOOT_TESTCARD
// 開機測試圖：四個角各一個 L 形（臂長不同：左上最長還有實心方塊）、角落標籤、TOP、中間大字。用場景渲染器畫進 framebuffer，整頁刷一次。
// 人眼一眼看得出面板有沒有動、直向 480×800 有沒有鏡像或轉錯。
void draw_testcard() {
  static weave_element els[32];
  unsigned n = 0;
  auto rect = [&](int x, int y, int w, int h) {
    weave_element &e = els[n++];
    memset(&e, 0, sizeof(e));
    e.kind = WEAVE_ELEM_RECT;
    e.has = WEAVE_HAS_X | WEAVE_HAS_Y | WEAVE_HAS_W | WEAVE_HAS_H;
    e.filled = 1;
    e.x = x;
    e.y = y;
    e.w = w;
    e.h = h;
    e.color = "black";
  };
  auto text = [&](int x, int y, const char *t, const char *tier) {
    weave_element &e = els[n++];
    memset(&e, 0, sizeof(e));
    e.kind = WEAVE_ELEM_TEXT;
    e.has = WEAVE_HAS_X | WEAVE_HAS_Y;
    e.x = x;
    e.y = y;
    e.color = "black";
    e.text = t;
    e.text_len = static_cast<uint32_t>(strlen(t));
    e.tier = tier;
  };
  const int W = g_board.scene.width, H = g_board.scene.height, T = 16;
  rect(0, 0, 160, T);  rect(0, 0, T, 160);  rect(32, 32, 48, 48);           // 左上：臂 160，另有實心方塊
  rect(W - 120, 0, 120, T);  rect(W - T, 0, T, 120);                        // 右上：臂 120
  rect(0, H - T, 80, T);  rect(0, H - 80, T, 80);                           // 左下：臂 80
  rect(W - 40, H - T, 40, T);  rect(W - T, H - 40, T, 40);                  // 右下：臂 40
  text(100, 40, "TL", "medium");
  text(W - 130, 40, "TR", "medium");
  text(100, H - 60, "BL", "medium");
  text(W - 130, H - 60, "BR", "medium");
  text(W / 2 - 21, 24, "TOP", "medium");
  text((W - 9 * 28) / 2, (H - 48) / 2, "EdgeWeave", "large");
  text((W - 7 * 14) / 2, (H - 48) / 2 + 64, "480x800", "medium");
#if !CONFIG_EW_RESCUE_IMAGE
  n = font_card_add(els, n, 32, W, H);
#endif
  weave_scene sc = {"white", els, n};
  const weave_status st = weave_render(&g_board.scene, &sc, g_fb, static_cast<size_t>(g_board.scene.width) * static_cast<size_t>(g_board.scene.height));
  if (st.code != WEAVE_OK) {
    ESP_LOGW(TAG, "test card rejected by the scene renderer: %s (element %d)", weave_code_name(st.code), static_cast<int>(st.element));
    return;
  }
  board::Present p;
  p.w = W;
  p.h = H;
  board::display_present(g_fb, W, H, g_board.scene.palette, g_board.scene.palette_count, &p);
}
#endif

#if CONFIG_EW_M0_BENCH
// M0 排版試驗把場景畫進 g_fb 之後，用這個函式交給面板並取回分項時間（板子層量的）。
int m0_present(void *, int partial, m0_present_stats *out) {
  board::Present p;
  p.partial = partial != 0;
  p.w = g_board.scene.width;
  p.h = g_board.scene.height;
  const int rc = board::display_present(g_fb, g_board.scene.width, g_board.scene.height, g_board.scene.palette, g_board.scene.palette_count, &p);
  const board::PresentStats &s = board::display_last_stats();
  out->rotate_ms = s.rotate_ms;
  out->send_ms = s.send_ms;
  out->busy_ms = s.busy_ms;
  out->ok = rc == 0;
  return rc;
}
#endif

}  // namespace

extern "C" void app_main(void) {
  ew_compat_init();  // 先於任何 log：遠端 log 緩衝掛上 ESP_LOG，並報告 OTA 分區（兼容層→Molt）
#if !CONFIG_EW_RESCUE_IMAGE
  panic_main_report();  // 緊接在開機分隔行之後：上一次當機的 core dump 摘要（task、例外、PC、回溯）寫進遠端 log，Hub 才讀得到
#endif
  drill_panic_at_boot();  // OTA 演練情境 3（Kconfig EW_DRILL_PANIC_AT_BOOT，預設關）：開機就 panic，驗證新映像開不起來會自動退回
  board::power_init();  // 最前面：TCA9555（USB_MUX_SEL 高）、電源腳、觸控重置、電量計、充電
  board::display_init();
#if !CONFIG_EW_RESCUE_IMAGE
  board::touch_init();  // 救援映像不要觸控與按鍵（沒登記，壞了也不影響救援）；沒初始化時 touch_present() 為 false、keys_poll() 回 false
  board::keys_init();
  clock_main_init();   // 時區、RTC → 系統時間、SNTP（sys.clock 的來源）
#endif
  board::vibe_pulse(0);  // 開機短震一次（原廠預設 35 ms）：證明馬達接上了
  esp_err_t e = nvs_flash_init();
  if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    nvs_flash_erase();
    nvs_flash_init();
  }
  build_board();

  g_fb = static_cast<uint8_t *>(heap_caps_malloc(node_fb_needed(&g_board), MALLOC_CAP_SPIRAM));
  g_node = static_cast<node *>(heap_caps_calloc(1, sizeof(node), MALLOC_CAP_SPIRAM));
  if (g_fb == nullptr || g_node == nullptr) {
    ESP_LOGE(TAG, "no PSRAM for the frame buffer (%u bytes) or the node (%u bytes)", static_cast<unsigned>(node_fb_needed(&g_board)), static_cast<unsigned>(sizeof(node)));
    for (;;) {
      vTaskDelay(pdMS_TO_TICKS(3600 * 1000));  // 沒有記憶體就不當機重開（重開也一樣）：停在這裡，USB 仍可燒錄
    }
  }
#if CONFIG_EW_RESCUE_IMAGE
  show_rescue(nullptr);  // 救援畫面（還沒有 IP）；連上 Wi-Fi 之後 p_connect 會再畫一次帶 IP 的
#elif CONFIG_METALIO_BOOT_TESTCARD
  draw_testcard();
#endif
  rt_selftest_run();  // 裝置端 Lua runtime 自我測試：只記 log，不影響開機
#if CONFIG_EW_EPD_BENCH && !CONFIG_EW_RESCUE_IMAGE
  {
    epd_bench_env env = {g_fb, g_board.scene.palette, g_board.scene.palette_count};
    epd_bench_run(&env);
  }
#endif
#if CONFIG_EW_M0_BENCH
  {
    m0_bench_env env = {g_fb, &g_board.scene, nullptr, m0_present};
    m0_bench_run(&env);
  }
#endif

  node_config cfg;
  node_config_defaults(&cfg);
  cfg.board = &g_board;
  cfg.name = EW_NODE_NAME;
  cfg.key = kNodeKey;
  cfg.key_len = sizeof(kNodeKey);
  cfg.deep = 1;
  cfg.battery_mode = 1;  // 螢幕亮著就不收尾、不深睡（見檔頭）
  cfg.touch_calibration = 0;  // 觸控座標原樣發布：原廠 portrait 就是晶片原生座標（identity）；核心預設不校準，這裡明寫是板子的決定（3.49 的 flip_x 校準不適用這塊板子）
  cfg.standby_checkin_s = kReconnectS;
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
#if !CONFIG_EW_RESCUE_IMAGE
  plat.power_record = p_power_record;  // 每次 woke 帶電源紀錄（Hub 存進 trace，weave device health 讀）
#endif
  plat.poll_key = p_key;
  plat.poll_touch = board::touch_present() ? p_touch : nullptr;  // 觸控 IC 讀不到就不登記
  plat.screen_is_on = p_screen_is_on;
  plat.wired_wait = p_wired_wait;
  plat.deep_sleep = p_sleep;
  plat.log = p_log;
  plat.clock_now = clock_main_now;  // sys.clock.now
#if !CONFIG_EW_RESCUE_IMAGE
  system_attach(&plat);  // 場景閘門（前景不是遠端 app 時，Hub 的 show 照收照回成功但不畫）與電量等數據點的本機出口
  plat.poll_key = p_key_remote;
  plat.poll_touch = board::touch_present() ? p_touch_remote : nullptr;
#endif
  core_lock_attach(&plat);  // 網路 task（node_run_cycle）與系統層的 ui／input task（node_local_*）共用 node 的互斥鎖
  ew_compat_attach(&plat);  // OTA、遠端重開機、遠端 log：全在兼容層（接 Molt），板子層不碰

  if (node_init(g_node, &cfg, &plat, g_fb, node_fb_needed(&g_board)) != 0) {
    ESP_LOGE(TAG, "node_init failed");
    for (;;) {
      vTaskDelay(pdMS_TO_TICKS(3600 * 1000));
    }
  }
  S.nudge = xSemaphoreCreateBinary();
  power_main_start(&g_board, g_node, drop_hub_link, nudge_reconnect);  // 待機、light sleep、電源鍵關機（T4）
#if !CONFIG_EW_RESCUE_IMAGE
  if (system_start(g_node, &g_node->plat) != 0) {  // 系統層：首頁在 ui task 裡開；失敗（沒有 PSRAM）就只剩 Hub 端的路，不重開機
    ESP_LOGE(TAG, "system layer did not start");
  }
#endif
  for (;;) {
    if (node_run_cycle(g_node) != 0) {  // 平台錯誤（例如隨機數失敗）：等一下再試，不重開機
      vTaskDelay(pdMS_TO_TICKS(5000));
    }
  }
}
