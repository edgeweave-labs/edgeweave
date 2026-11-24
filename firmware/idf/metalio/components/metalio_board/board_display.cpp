#include "board_display.hpp"

#include "board_power.hpp"

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "metalio_logic.h"
#include "metalio_pins.h"
#include "sdkconfig.h"
#include "ssd1677.h"
#if CONFIG_PM_ENABLE
#include "esp_pm.h"
#endif

namespace board {
namespace {

constexpr const char *kTag = "epd";

ssd1677_t *g_epd = nullptr;
bool g_started = false;      // 面板硬體重置＋初始化成功過（失敗後重來）
bool g_panel_known = false;  // 面板上有一個完整畫過的畫面（局刷要靠 0x26 還是上一幀）
bool g_last_failed = false;
int g_shadow_owner = 0;      // 上一次成功的 present 是誰送的（Present.owner）：影子（面板上的畫面）是那個人的畫面；0＝不保證（局部只信 owner 相同而且不是 0 的外框）
uint8_t g_map[16];
bool g_map_ready = false;
PresentStats g_stats;
SemaphoreHandle_t g_lock = nullptr;   // 遞迴互斥鎖
bool g_frozen = false;               // 關機畫面之後不再刷新
bool g_busy_sleep = false;           // the CPU sleeps while the panel refreshes (display_busy_sleep); read and written only with the panel lock held
constexpr uint32_t kPresentLockMs = 30000;   // 等別人刷完的上限：整頁最久 10 秒（SOURCE.md 偏差 10）＋重新初始化 3 秒，30 秒夠了

// 電源管理鎖：整個刷新（轉換、SPI 傳輸、等 BUSY）期間不讓 APB 時脈降下來（原廠 lvgl_display.cc：`esp_pm_lock_create(ESP_PM_APB_FREQ_MAX, 0, "display_update")`，
// 一次畫面更新的開頭 acquire、結尾 release）。現在 CPU 頻率固定（min＝max，power_main 的 cpu_freq_set），鎖等於沒有效果；有了它，之後允許降頻時 SPI 時序不會變（SOURCE.md 偏差 46）。
#if CONFIG_PM_ENABLE
esp_pm_lock_handle_t g_pm_lock = nullptr;
#endif
void pm_hold() {
#if CONFIG_PM_ENABLE
  if (g_pm_lock != nullptr) {
    esp_pm_lock_acquire(g_pm_lock);
  }
#endif
}
void pm_drop() {
#if CONFIG_PM_ENABLE
  if (g_pm_lock != nullptr) {
    esp_pm_lock_release(g_pm_lock);
  }
#endif
}

// 優化檔（0xC4／0xCC）刷完類比電路還開著：閒置這麼久之後關掉（面板長時間通著高壓對電子紙不好；原廠的優化檔路徑沒有人去關，見 SOURCE.md 偏差 36）
constexpr uint32_t kSettleMs = 2000;
esp_timer_handle_t g_settle = nullptr;

void fail_panel(const char *why, esp_err_t e) {
  ESP_LOGE(kTag, "%s: %s; the next refresh reinitialises the panel and goes full", why, esp_err_to_name(e));
  g_last_failed = true;
  g_started = false;  // 下一次從硬體重置重來
  g_panel_known = false;
  g_shadow_owner = 0;
}

void arm_settle();

// The hook of the SSD1677 driver: the wait that ends a refresh sleeps (board::busy_sleep) while the power loop has allowed it.
int busy_sleep_hook(uint32_t max_ms) { return g_busy_sleep ? busy_sleep(max_ms) : -1; }

void settle_cb(void *) {
  if (g_epd == nullptr || !ssd1677_analog_on(g_epd)) {
    return;
  }
  if (!display_acquire(0)) {  // esp_timer 的 task 不能卡住：刷新中就一秒後再試
    arm_settle();
    return;
  }
  const esp_err_t e = ssd1677_power_down(g_epd);
  if (e != ESP_OK) {
    fail_panel("analog power-off failed", e);
  }
  display_release();
}

void arm_settle() {
  if (g_settle == nullptr) {
    esp_timer_create_args_t a = {};
    a.callback = settle_cb;
    a.name = "epd_settle";
    if (esp_timer_create(&a, &g_settle) != ESP_OK) {
      g_settle = nullptr;
      return;
    }
  }
  esp_timer_stop(g_settle);  // 沒在跑時回錯誤，忽略
  esp_timer_start_once(g_settle, static_cast<uint64_t>(kSettleMs) * 1000);
}

bool start_panel() {
  const esp_err_t e = ssd1677_start(g_epd);
  g_started = (e == ESP_OK);
  if (!g_started) {
    ESP_LOGE(kTag, "SSD1677 init failed: %s (BUSY timeouts so far %u)", esp_err_to_name(e), static_cast<unsigned>(ssd1677_timeouts(g_epd)));
  } else {
    ESP_LOGI(kTag, "SSD1677 ready %dx%d", ML_PANEL_W, ML_PANEL_H);
  }
  g_panel_known = false;  // 重新初始化之後面板上是什麼不確定
  g_shadow_owner = 0;
  return g_started;
}

}  // namespace

bool display_init() {
  if (g_lock == nullptr) {
    g_lock = xSemaphoreCreateRecursiveMutex();
  }
#if CONFIG_PM_ENABLE
  if (g_pm_lock == nullptr && esp_pm_lock_create(ESP_PM_APB_FREQ_MAX, 0, "display_update", &g_pm_lock) != ESP_OK) {
    ESP_LOGW(kTag, "pm lock not created: refreshes run without it");
    g_pm_lock = nullptr;
  }
#endif
  ssd1677_cfg_t cfg = {};
  cfg.host = SPI3_HOST;
  cfg.mosi = ML_PIN_EPD_MOSI;
  cfg.sclk = ML_PIN_EPD_SCLK;
  cfg.cs = ML_PIN_EPD_CS;
  cfg.dc = ML_PIN_EPD_DC;
  cfg.rst = ML_PIN_EPD_RST;
  cfg.busy = ML_PIN_EPD_BUSY;
  cfg.clk_hz = ML_EPD_SPI_HZ;
  cfg.busy_sleep = busy_sleep_hook;
  const esp_err_t e = ssd1677_new(&cfg, &g_epd);
  if (e != ESP_OK) {
    ESP_LOGE(kTag, "SSD1677 setup failed: %s; display disabled (the node keeps running)", esp_err_to_name(e));
    g_epd = nullptr;
    return false;
  }
#if defined(CONFIG_METALIO_EPD_OPT_PATH)
  ssd1677_set_opt_path(g_epd, true);  // Kconfig METALIO_EPD_OPT_PATH（預設關）
#endif
  return start_panel();
}

bool display_acquire(uint32_t timeout_ms) { return g_lock != nullptr && xSemaphoreTakeRecursive(g_lock, pdMS_TO_TICKS(timeout_ms)) == pdTRUE; }

void display_release() {
  if (g_lock != nullptr) {
    xSemaphoreGiveRecursive(g_lock);
  }
}

bool display_busy_sleep(bool on) {
  if (!display_acquire(kPresentLockMs)) {
    return false;   // a refresh is still running after the longest time one can take: leave the flag as it is
  }
  g_busy_sleep = on;
  display_release();
  return true;
}

void display_freeze() {
  if (g_epd != nullptr && ssd1677_analog_on(g_epd) && display_acquire(1000)) {
    (void)ssd1677_power_down(g_epd);  // 關機畫面之後面板不再動：類比不能留著開
    display_release();
  }
  g_frozen = true;
  ESP_LOGW(kTag, "display frozen: the power-off screen stays");
}

const PresentStats &display_last_stats() { return g_stats; }

bool display_present_ready() { return g_epd != nullptr && g_started && !g_last_failed; }

bool display_set_opt_path(bool opt) {
  if (g_epd == nullptr || !display_acquire(kPresentLockMs)) {
    return false;
  }
  const esp_err_t e = ssd1677_set_opt_path(g_epd, opt);
  display_release();
  if (e != ESP_OK) {
    fail_panel("opt path switch failed", e);
    return false;
  }
  return true;
}

int display_present_gray(const uint8_t *lsb, const uint8_t *msb) {
  if (g_frozen || g_epd == nullptr || !display_acquire(kPresentLockMs)) {
    return -1;
  }
  int rc = -1;
  pm_hold();
  if (g_started && g_panel_known && !g_last_failed) {
    const int64_t t0 = esp_timer_get_time();
    const esp_err_t e = ssd1677_present_gray(g_epd, lsb, msb);
    const int64_t t1 = esp_timer_get_time();
    g_stats.busy_ms = ssd1677_last_busy_ms(g_epd);
    const uint32_t total = static_cast<uint32_t>((t1 - t0) / 1000);
    g_stats.send_ms = total > g_stats.busy_ms ? total - g_stats.busy_ms : 0;
    g_stats.rotate_ms = 0;
    g_stats.prep_ms = 0;
    g_stats.partial = false;
    g_stats.mode = ML_RM_GRAY;
    g_stats.rect_w = ML_PANEL_W;
    g_stats.rect_h = ML_PANEL_H;
    g_shadow_owner = 0;  // 面板上有灰階疊在黑白底上，呼叫端的「上一張」不再等於影子
    if (e == ESP_OK) {
      rc = 0;
    } else {
      fail_panel("gray refresh failed", e);
    }
  } else {
    ESP_LOGE(kTag, "gray refresh needs a trusted black-and-white picture on the panel first");
  }
  pm_drop();
  display_release();
  return rc;
}

static int present_locked(const uint8_t *fb, int w, int h, const char *const *palette, unsigned palette_count, const Present *p);

int display_present(const uint8_t *fb, int w, int h, const char *const *palette, unsigned palette_count, const Present *p) {
  if (g_frozen) {
    return -1;
  }
  if (!display_acquire(kPresentLockMs)) {
    ESP_LOGE(kTag, "display busy for more than %u ms; this frame is dropped", static_cast<unsigned>(kPresentLockMs));
    return -1;
  }
  pm_hold();
  const int rc = g_frozen ? -1 : present_locked(fb, w, h, palette, palette_count, p);
  pm_drop();
  display_release();
  return rc;
}

static int present_locked(const uint8_t *fb, int w, int h, const char *const *palette, unsigned palette_count, const Present *p) {
  if (g_epd == nullptr) {
    return -1;
  }
  if (w != ML_LOGIC_W || h != ML_LOGIC_H) {
    ESP_LOGE(kTag, "unexpected framebuffer %dx%d (want %dx%d)", w, h, ML_LOGIC_W, ML_LOGIC_H);
    return -1;
  }
  if (!g_map_ready) {
    const unsigned bad = ml_build_map(palette, palette_count, g_map);
    if (bad != 0) {
      ESP_LOGE(kTag, "palette has %u colour name(s) the panel does not know (only white and black)", bad);
      return -1;
    }
    g_map_ready = true;
  }
  if (!g_started && !start_panel()) {
    g_last_failed = true;
    return -1;
  }
  const bool want_partial = p != nullptr && p->partial;
  const int mode = ml_epd_pick_mode(want_partial, p != nullptr && p->fast, p != nullptr && p->standby, g_panel_known, g_last_failed);
  const int64_t t0 = esp_timer_get_time();
  uint8_t *frame = nullptr;
  esp_err_t e = ssd1677_frame_begin(g_epd, mode == ML_RM_PARTIAL, &frame);   // 先做完上一次局部刷新留下的 RAM 收尾
  if (e != ESP_OK) {
    fail_panel("frame prepare failed", e);
    return -1;
  }
  // 局部：核心給的外框換成面板視窗，只轉換、只送那一塊（外框外面的畫面和影子一樣，核心用同一份舊畫面比出來的）；沒有外框或外框蓋滿整面板就整面板
  ml_rect win = {0, 0, ML_PANEL_W, ML_PANEL_H};
  bool windowed = false;
  const bool rect_trusted = p != nullptr && p->owner != 0 && p->owner == g_shadow_owner;
  if (mode == ML_RM_PARTIAL && rect_trusted && ml_region_from_scene(p->x, p->y, p->w, p->h, &win) == 0 && !ml_region_is_whole(&win)) {
    windowed = true;
  } else {
    win = {0, 0, ML_PANEL_W, ML_PANEL_H};
  }
  const int64_t t1 = esp_timer_get_time();
  if (windowed) {
    ml_idx_to_panel_region(fb, g_map, &win, frame);
  } else {
    ml_idx_to_panel(fb, g_map, frame);
  }
  const int64_t t2 = esp_timer_get_time();
  if (mode == ML_RM_PARTIAL) {
    e = ssd1677_present_partial(g_epd, windowed ? &win : nullptr);
  } else {
    e = ssd1677_present_full(g_epd, mode);
  }
  const int64_t t3 = esp_timer_get_time();
  g_stats.rotate_ms = static_cast<uint32_t>((t2 - t1) / 1000);
  g_stats.busy_ms = ssd1677_last_busy_ms(g_epd);
  g_stats.prep_ms = ssd1677_last_prep_ms(g_epd);
  const uint32_t present_ms = static_cast<uint32_t>((t3 - t2) / 1000);
  g_stats.send_ms = present_ms > g_stats.busy_ms ? present_ms - g_stats.busy_ms : 0;
  g_stats.partial = mode == ML_RM_PARTIAL;
  g_stats.mode = mode;
  g_stats.rect_w = windowed ? win.w : ML_PANEL_W;
  g_stats.rect_h = windowed ? win.h : ML_PANEL_H;
  if (p != nullptr) {
    static const char *const kName[] = {"full", "fast", "partial", "standby", "gray"};
    ESP_LOGI(kTag, "epd refresh mode=%s rect=%d,%d,%d,%d debt=%u win=%dx%d busy_ms=%u prep_ms=%u rotate_ms=%u total_ms=%u%s", kName[mode], p->x, p->y, p->w, p->h,
             p->ghost, g_stats.rect_w, g_stats.rect_h, static_cast<unsigned>(g_stats.busy_ms), static_cast<unsigned>(g_stats.prep_ms),
             static_cast<unsigned>(g_stats.rotate_ms), static_cast<unsigned>((t3 - t0) / 1000), e == ESP_OK ? "" : " FAILED");
  }
  if (e != ESP_OK) {
    fail_panel("refresh failed", e);
    return -1;
  }
  g_last_failed = false;
  g_panel_known = true;
  g_shadow_owner = p != nullptr ? p->owner : 0;
  if (ssd1677_analog_on(g_epd)) {
    arm_settle();
  }
  return 0;
}

}  // namespace board
