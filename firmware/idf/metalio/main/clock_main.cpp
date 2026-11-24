// 時鐘：RTC（PCF8563）＋SNTP → 系統時間 → node_core 的 sys.clock.now。見 clock_main.h。
// 來源標記：rtc＝開機時用 RTC 設的（斷網也準）；sntp＝網路對過時（並寫回了 RTC）；none＝還沒有可信的時間。
// 和原廠的差別（SOURCE.md 偏差 24）：RTC 的 VL 位元為 1（晶片曾斷電）時原廠仍然套用，我們不套用（寧可顯示「沒有時間」，也不顯示一個錯的時間）。
#include "clock_main.h"

#include <atomic>
#include <cstdlib>
#include <ctime>
#include <sys/time.h>

#include "board_rtc.hpp"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace {

constexpr const char *kTag = "clock";

// 時區固定 UTC+8（owner 在台灣）；POSIX TZ 字串的符號是反的，所以 UTC+8 寫成 "CST-8"。兩個值要一起改。
constexpr int kTzOffsetMin = 8 * 60;
constexpr const char *kTzPosix = "CST-8";
constexpr time_t kSaneEpoch = 1577836800;   // 2020-01-01：早於它的時間一定不是真的（沒設過的系統時間是 1970）
constexpr int kTaskStackBytes = 4096;
constexpr int kPollMs = 2000;               // 對時 task 的週期：看有沒有 IP、有沒有剛對上時

enum Source { kNone = 0, kRtc = 1, kSntp = 2 };
std::atomic<int> g_source{kNone};
std::atomic<bool> g_synced{false};          // SNTP 回呼只設旗標（它在 lwIP 的 task 裡），寫 RTC 由本 task 做
bool g_sntp_started = false;

const char *source_name(int s) { return s == kSntp ? "sntp" : s == kRtc ? "rtc" : "none"; }

bool have_ip() {
  // esp_netif 的清單鎖在 esp_netif_init 才建立（app_main 第一次連線時）；Wi-Fi 初始化了就代表 netif 已經就緒，之前呼叫它會對一個還不存在的鎖取鎖而 assert
  wifi_mode_t mode;
  if (esp_wifi_get_mode(&mode) != ESP_OK) {
    return false;
  }
  esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
  esp_netif_ip_info_t ip;
  return sta != nullptr && esp_netif_get_ip_info(sta, &ip) == ESP_OK && ip.ip.addr != 0;
}

void on_sync(struct timeval *) { g_synced.store(true, std::memory_order_release); }

void start_sntp() {
  // 兩個公開伺服器擇一可用就好（owner 決定）；要兩個名額：sdkconfig.defaults 的 CONFIG_LWIP_SNTP_MAX_SERVERS=2
  esp_sntp_config_t cfg = ESP_NETIF_SNTP_DEFAULT_CONFIG_MULTIPLE(2, ESP_SNTP_SERVER_LIST("time.google.com", "pool.ntp.org"));
  cfg.sync_cb = on_sync;
  const esp_err_t e = esp_netif_sntp_init(&cfg);
  if (e != ESP_OK) {
    ESP_LOGW(kTag, "SNTP start failed: %s (will retry)", esp_err_to_name(e));
    return;
  }
  g_sntp_started = true;
  ESP_LOGI(kTag, "SNTP started (time.google.com, pool.ntp.org)");
}

void write_rtc() {
  if (!board::rtc_present()) {
    return;
  }
  const time_t now = time(nullptr);
  struct tm local = {};
  if (localtime_r(&now, &local) == nullptr || board::rtc_set(&local) != 0) {
    ESP_LOGW(kTag, "RTC write after SNTP failed; the system time is still right");
    return;
  }
  ESP_LOGI(kTag, "RTC <- %04d-%02d-%02d %02d:%02d:%02d (local)", local.tm_year + 1900, local.tm_mon + 1, local.tm_mday, local.tm_hour, local.tm_min, local.tm_sec);
}

void clock_task(void *) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(kPollMs));
    if (!g_sntp_started && have_ip()) {
      start_sntp();
    }
    if (g_synced.exchange(false, std::memory_order_acq_rel)) {
      if (time(nullptr) >= kSaneEpoch) {
        g_source.store(kSntp, std::memory_order_release);
        ESP_LOGI(kTag, "SNTP synced");
        write_rtc();
      }
    }
  }
}

}  // namespace

void clock_main_init(void) {
  setenv("TZ", kTzPosix, 1);
  tzset();
  if (board::rtc_init()) {
    struct tm t = {};
    const int rc = board::rtc_get(&t);
    if (rc == 0) {
      const time_t ts = mktime(&t);   // RTC 存本地時間，用 TZ 換成 UTC（原廠 ApplyRtcToSystem 也是 mktime）
      if (ts >= kSaneEpoch) {
        const struct timeval tv = {ts, 0};
        if (settimeofday(&tv, nullptr) == 0) {
          g_source.store(kRtc, std::memory_order_release);
          ESP_LOGI(kTag, "system time <- RTC %04d-%02d-%02d %02d:%02d:%02d (local, UTC%+d)", t.tm_year + 1900, t.tm_mon + 1, t.tm_mday, t.tm_hour, t.tm_min,
                   t.tm_sec, kTzOffsetMin / 60);
        }
      } else {
        ESP_LOGW(kTag, "RTC holds a date before 2020; not used");
      }
    } else if (rc == 1) {
      ESP_LOGW(kTag, "RTC VL bit is set (the chip lost power): time not trusted, waiting for SNTP");
    } else {
      ESP_LOGW(kTag, "RTC could not be read; waiting for SNTP");
    }
  }
  if (xTaskCreate(clock_task, "clock", kTaskStackBytes, nullptr, 3, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "clock task not started: no SNTP");
  }
}

int clock_main_epoch_ms(int64_t *epoch_ms) {
  struct timeval tv = {};
  if (g_source.load(std::memory_order_acquire) == kNone || gettimeofday(&tv, nullptr) != 0 || tv.tv_sec < kSaneEpoch) {
    return -1;
  }
  *epoch_ms = static_cast<int64_t>(tv.tv_sec) * 1000 + tv.tv_usec / 1000;
  return 0;
}

int clock_main_now(void *, node_clock *out) {
  const time_t now = time(nullptr);
  const int src = g_source.load(std::memory_order_acquire);
  if (src == kNone || now < kSaneEpoch) {
    out->source = source_name(kNone);   // 還沒有可信的時間：數字欄位維持 0（呼叫端已清成 0）
    return 0;
  }
  struct tm l = {};
  if (localtime_r(&now, &l) == nullptr) {
    return -1;
  }
  out->epoch = static_cast<int64_t>(now);
  out->tz_offset_min = kTzOffsetMin;
  out->y = l.tm_year + 1900;
  out->mo = l.tm_mon + 1;
  out->d = l.tm_mday;
  out->h = l.tm_hour;
  out->mi = l.tm_min;
  out->s = l.tm_sec;
  out->wday = l.tm_wday;
  out->source = source_name(src);
  return 0;
}
