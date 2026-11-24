// 電源迴圈。見 power_main.h。規則在 firmware/ew_system/power_policy.c（可攜純函式，主機上測）；這裡只負責接硬體。
// 每一個等待都有上限；light sleep 前後的硬體順序在板子層 board::light_sleep、關機序列在 board::power_off_*（逐項對照原廠，偏差見 SOURCE.md）。
#include "power_main.h"

#include <atomic>
#include <cstdio>
#include <cstring>

#include "board_display.hpp"
#include "board_keys.hpp"
#include "board_power.hpp"
#include "charger.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "clock_main.h"
#include "ew_compat.h"
#include "ew_fonts.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_shell.h"
#include "power_policy.h"
#include "sdkconfig.h"
#include "shutdown_screen.h"
#include "system_main.h"   // 進／出待機頁、待機頁的時鐘
#include "weave_contract.h"

namespace {

constexpr const char *kTag = "power";
constexpr int kTickMs = 250;
constexpr int kBusyPollMs = 20;                  // while the system layer draws a tick or a redraw: look often, so the CPU goes back to sleep as soon as it is done
constexpr int kStackBytes = 8192;   // 關機時在這個 task 裡跑場景渲染器
constexpr int kLinkDropMs = 500;                // 叫連線關掉後，等核心結束這一輪的時間（有上限）
constexpr uint32_t kSleepRetryMs = 5000;        // light sleep 進不去之後多久再試
constexpr uint32_t kStandbyRetryMs = 1000;      // 閒置鎖定請求之後至少隔這麼久才再請求（只管閒置這條路，電源鍵不經這裡；待機頁起不來時不要每個 tick 都請求；一次成功的請求下一輪就是「請求中」，不會走到這裡）
constexpr uint32_t kShutdownLockMs = 30000;     // 等面板刷完（和 board_display 的上限一致）

const node_board *g_board = nullptr;
node *g_node = nullptr;                    // 核心：問「Hub 說沒有更多了嗎」（node_hub_settled）
void (*g_drop_link)(void) = nullptr;
void (*g_nudge)(void) = nullptr;           // 醒來、Wi-Fi 重新啟動之後，叫核心立刻重連（不要等它睡眠的剩餘時間）
constexpr uint32_t kStatsPeriodMs = 600000;   // 醒著時每 10 分鐘一行電源統計；睡前也會印一行

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

// ---- 電源紀錄（docs/design/metalio-power.md「Measurement first」）：自開機起累計；power task 寫、net task（發 woke 時）讀。
// Awake time is counted by tier (ew_power_tier): T0 the minute tick, T1 sync, T2 the user, T3 maintenance (OTA). Asleep time is the light sleep milliseconds the board layer measured.
struct Acct {
  std::atomic<uint32_t> awake_ms[4];
  std::atomic<uint32_t> asleep_ms;
  std::atomic<uint32_t> syncs;
  std::atomic<uint32_t> wakes;      // light sleeps that ended (timer, power key, touch): the wakes of the power record
  std::atomic<uint32_t> wifi_ms;    // Wi-Fi radio time of the intervals that already closed; the one that is open is added when the record is read (g_wifi_on_at)
} A;
std::atomic<uint32_t> g_wifi_on_at{0};   // when the radio came up (the boot, or radio_up); meaningful while g_wifi_off is false

// ---- Wi-Fi：light sleep 前停、醒來重連（原廠 PauseForLp／ResumeFromLp 同樣做法；只 stop／start，不 deinit、不毀 netif）。
// 電源迴圈是 Wi-Fi 睡眠的唯一擁有者（g_wifi_off）：計時器醒來（同步窗口）馬上開；使用者叫醒（碰螢幕、按鍵）在鎖定畫面等滑桿的時候不開，解鎖了才開——
// 沒解鎖的碰觸 4 秒後回去睡，不為它付 Wi-Fi 重連的電。
std::atomic<bool> g_wifi_off{false};   // 先於 esp_wifi_stop 設、先於 esp_wifi_start 清：停的過程中補上來的斷線事件不會被當成要重連（power_main_radio_off）

void wifi_pause() {
  const esp_err_t e = esp_wifi_stop();
  if (e != ESP_OK && e != ESP_ERR_WIFI_NOT_INIT) {
    ESP_LOGW(kTag, "wifi stop: %s", esp_err_to_name(e));
  }
}

void wifi_resume() {
  const esp_err_t e = esp_wifi_start();   // STA_START 事件由 app_main 的處理函式接手 esp_wifi_connect()
  if (e == ESP_OK) {
    esp_wifi_set_ps(WIFI_PS_MIN_MODEM);   // 和 app_main 開機時同一個省電模式
  } else if (e != ESP_ERR_WIFI_NOT_INIT) {
    ESP_LOGW(kTag, "wifi start: %s", esp_err_to_name(e));
  }
}

// 睡前：到 Hub 的連線先關、等核心結束這一輪、停 Wi-Fi。已經停著（使用者叫醒又沒解鎖）就什麼都不做。
// The radio owns one more thing: the CPU may sleep through a panel refresh (display_busy_sleep) exactly while the radio is off. A light sleep with Wi-Fi running is not allowed, so radio_up forbids it
// before Wi-Fi starts (it waits for a refresh in flight, which holds the panel lock), and radio_down allows it only after Wi-Fi is stopped.
void radio_down() {
  if (g_wifi_off) {
    return;
  }
  if (g_drop_link != nullptr) {
    g_drop_link();
    vTaskDelay(pdMS_TO_TICKS(kLinkDropMs));
  }
  A.wifi_ms.fetch_add(ew_power_elapsed_ms(now_ms(), g_wifi_on_at.load()), std::memory_order_relaxed);   // the radio time of the interval that closes now
  g_wifi_off = true;   // 先設：esp_wifi_stop 之後的 DISCONNECTED 事件在 app_main 的處理函式裡看到它，就不再叫 esp_wifi_connect()
  wifi_pause();
#if CONFIG_METALIO_LIGHT_SLEEP
  board::display_busy_sleep(true);
#endif
}

// 醒來（計時器）或解鎖之後：開 Wi-Fi，叫核心立刻重連（不要等它睡眠的剩餘時間）；上一條連線留下的「沒有更多了」不算數。
void radio_up() {
  if (!g_wifi_off) {
    return;
  }
#if CONFIG_METALIO_LIGHT_SLEEP
  board::display_busy_sleep(false);   // before Wi-Fi starts (see radio_down)
#endif
  g_wifi_on_at = now_ms();
  g_wifi_off = false;    // 先清再開：開了之後任何斷線事件（連不上 AP）都要由處理函式重連；STA_START 事件由它接手第一次 esp_wifi_connect()
  wifi_resume();
  if (g_node != nullptr) {
    node_hub_settled_clear(g_node);
  }
  if (g_nudge != nullptr) {
    g_nudge();
  }
}

// ---- 畫面：關機畫面與低電量提示（firmware/ew_system/metalio/shutdown_screen.c，用 C 現畫、不經 Lua）。放在自己的緩衝（PSRAM），不動節點的 framebuffer。
// 整頁刷新之後才呼叫 power_off_now（呼叫者的順序）；任何一步失敗只記 log、照樣關機（關機一定要成功）。

// 把畫好的 fb 整頁刷到面板（拿住面板鎖，最多等 kShutdownLockMs）。回 true＝刷了。
bool present_full(const uint8_t *fb, int W, int H) {
  if (!board::display_acquire(kShutdownLockMs)) {
    ESP_LOGW(kTag, "panel still busy after %u ms; powering off without the screen", static_cast<unsigned>(kShutdownLockMs));
    return false;
  }
  board::Present p;
  p.w = W;
  p.h = H;   // partial＝false：整頁（關機畫面要一次洗乾淨，原廠 EpdShutdownFullFb）
  p.standby = true;   // 原廠 FullRefreshBothSame(…, SSD1677_EPAPER_REFRESH_STANDBY)：關機畫面與低電量提示都用 T11 的 STANDBY 模式，不另開路徑
  const int rc = board::display_present(fb, W, H, g_board->scene.palette, g_board->scene.palette_count, &p);
  ESP_LOGI(kTag, "full refresh of the power screen %s", rc == 0 ? "done" : "FAILED");
  board::display_release();
  return rc == 0;
}

// 配一個畫面緩衝與工作區（PSRAM）、畫、整頁刷、釋放。kind＝0 關機畫面、1 低電量提示。
void draw_screen(int kind, int reason, int battery_pct) {
  if (g_board == nullptr) {
    return;
  }
  const int W = g_board->scene.width, H = g_board->scene.height;
  const size_t fb_size = static_cast<size_t>(W) * static_cast<size_t>(H);
  uint8_t *fb = static_cast<uint8_t *>(heap_caps_malloc(fb_size, MALLOC_CAP_SPIRAM));
  void *work = heap_caps_malloc(EW_SHUTDOWN_WORK_BYTES, MALLOC_CAP_SPIRAM);
  if (fb == nullptr || work == nullptr) {
    ESP_LOGW(kTag, "no PSRAM for the power screen; powering off without it");
    heap_caps_free(fb);
    heap_caps_free(work);
    return;
  }
  const ew_font_set *fonts = ew_fonts_text();
  ew_shutdown_canvas cv = {};
  cv.spec = &g_board->scene;
  cv.f16 = ew_font_pick(fonts, 16);
  cv.f28 = ew_font_pick(fonts, 28);
  cv.work = work;
  cv.work_cap = EW_SHUTDOWN_WORK_BYTES;
  cv.pixels = fb;
  cv.pixels_size = fb_size;
  int rc;
  if (kind == 1) {
    rc = ew_lowbatt_render(&cv, battery_pct, nullptr);
  } else {
    ew_shutdown_info in = {};
    in.reason = reason;
    in.title = system_device_title();   // 裝置名稱：節點的顯示名稱（沒有就 "PDA"），平台不寫死個人稱呼
    system_keymap(&in.keymap);   // 目前的按鍵對照表：改了用途，關機圖跟著變
    node_clock clk = {};
    if (clock_main_now(nullptr, &clk) == 0 && clk.source != nullptr && strcmp(clk.source, "none") != 0) {
      in.has_time = 1;
      in.mon = clk.mo;
      in.day = clk.d;
      in.hour = clk.h;
      in.min = clk.mi;
    }
    in.battery_pct = battery_pct;
    in.todo_n = 0;   // 關機前未完成的待辦：骨架（沒有待辦提供者就不印這一區）
    rc = ew_shutdown_render(&cv, &in, nullptr);
  }
  if (rc == 0) {
    present_full(fb, W, H);
  } else {
    ESP_LOGW(kTag, "power screen not drawn (rc=%d); powering off without it", rc);
  }
  heap_caps_free(fb);
  heap_caps_free(work);
}

int battery_percent() { return ml_battery_pct(board::battery_millivolts()); }

void draw_power_off(int reason) { draw_screen(0, reason, battery_percent()); }

[[noreturn]] void shutdown_now(int reason) {
  ESP_LOGW(kTag, "powering off (%s)", reason == EW_SHUTDOWN_LOW_BATTERY ? "battery too low" : "power key held");
  board::power_off_prepare();   // 原廠順序：觸控先睡、PA 關、軌保持；然後才畫關機畫面
  draw_power_off(reason);
  board::display_freeze();   // 之後 Hub 推來的畫面不能蓋掉它（原廠 freeze_updates）
  board::power_off_now();
}

// 低電量關機（原廠 battery_uv_shutdown.cc:30-48,86-108）：觸控先睡 → 全螢幕提示（整頁）→ 停 2 秒 → 走一般關機流程（關機畫面、脈衝）。
// 提示與等待期間一直拿著面板鎖（遞迴鎖，shutdown_now 之後會再拿），Hub 推來的畫面蓋不掉提示；每一步都有上限。
[[noreturn]] void low_battery_shutdown(uint32_t mv) {
  ESP_LOGW(kTag, "vbat=%u mV below %u: low-battery notice, then power off", static_cast<unsigned>(mv), static_cast<unsigned>(METALIO_POWER.batt_shutdown_mv));
  board::power_off_prepare();
  (void)board::display_acquire(kShutdownLockMs);   // 沒拿到鎖就照樣往下走：關機畫面自己會再試一次，拿不到也照樣送脈衝
  draw_screen(1, EW_SHUTDOWN_LOW_BATTERY, battery_percent());
  vTaskDelay(pdMS_TO_TICKS(METALIO_POWER.batt_notice_ms));
  shutdown_now(EW_SHUTDOWN_LOW_BATTERY);
}

// 電源迴圈自己的狀態只有時間、計數與「上一次醒來是誰叫的」；鎖定（待機）不在這裡：它由系統層擁有，每一輪問 system_lock_state。
struct State {
  int tier = EW_TIER_T2;          // 現在醒著算在哪一層
  uint32_t acct_at_ms = 0;        // 醒著時間算到哪（每個 tick 與睡前結算）
  uint32_t stats_at_ms = 0;       // 上一行電源統計的時間
  uint32_t stats_awake_ms = 0, stats_asleep_ms = 0;   // 上一行統計當下的累計值（算「這段時間醒著的比例」）
  int cpu_mhz = 0;                // 目前套用的 CPU 頻率；0＝還沒設
  int wake = EW_WAKE_TIMER;       // 最近一次 light sleep 是誰叫醒的；解鎖（沒鎖）就清回計時器
  uint32_t last_wake_ms = 0;
  bool slept = false;             // 睡過至少一次（since_wake 才有意義）
  uint32_t sleep_retry_at_ms = 0;
  uint32_t standby_retry_at_ms = 0;   // 這個時間以後才可以再請求閒置鎖定（kStandbyRetryMs）
  uint32_t slept_in_standby_ms = 0;     // 這一次鎖定以來 light sleep 計時器睡掉的時間下限（esp_timer 在睡眠中不前進時的保險，見 standby_ms）；沒鎖就歸零
  bool was_locked = false;              // last iteration was locked (to see the moment the lock begins)
  bool sync_window = false;             // the wake that is going on opened a sync window (the radio is on); a tick-only wake leaves it false
  bool redraw_asked = false;            // this sync window's redraw of the lock screen was asked for
  uint32_t sync_ref_ms = 0;             // when the last sync window began (or the lock began)
  uint32_t slept_since_sync_ms = 0;     // minute-timer sleeps since then: a lower bound of the time since the last sync window, for when esp_timer does not count light sleep (see standby_ms)
  bool busy_prev = false;               // the system layer was busy at the last look: the next look comes sooner
  uint32_t next_batt_check_ms = 0;      // 下一次低電量檢查
} S;

// 從深睡醒來的開機（落在鎖定畫面）：不是計時器醒來，使用者要看得到滑桿；政策給它 boot_lock_ms，這段時間從開機算起。第一次 light sleep 之後就是一般的醒來。
bool g_boot_from_deep_sleep = false;

// 把醒著的時間結算進現在這一層。
void acct_flush(uint32_t now) {
  const uint32_t dt = ew_power_elapsed_ms(now, S.acct_at_ms);
  A.awake_ms[S.tier].fetch_add(dt, std::memory_order_relaxed);
  S.acct_at_ms = now;
}

uint32_t awake_total() {
  uint32_t s = 0;
  for (auto &a : A.awake_ms) s += a.load(std::memory_order_relaxed);
  return s;
}

// 一行電源統計：電壓、百分比、VBUS、現在這層、各層醒著與睡著的累計，以及「從上一行到現在醒著的比例」。
void log_stats(const char *why, uint32_t now) {
  const uint32_t mv = board::battery_millivolts();
  const uint32_t aw = awake_total(), as = A.asleep_ms.load(std::memory_order_relaxed);
  const uint32_t d_aw = aw - S.stats_awake_ms, d_as = as - S.stats_asleep_ms;
  const uint32_t span = d_aw + d_as;
  uint8_t reg1e = 0;
  const bool have1e = board::charger_status_raw(&reg1e);   // REG 0x1E 原值：找 VBUS_STAT 之外可靠的輸入位元用（SOURCE.md 偏差 51）
  ESP_LOGI(kTag, "stats(%s): %u mV %d%% vbus=%d reg1e=0x%02x%s tier=T%d awake T0/T1/T2/T3=%u/%u/%u/%u s asleep=%u s ticks=%u syncs=%u; since last line awake %u%% of %u s",
           why, static_cast<unsigned>(mv), ml_battery_pct(mv), board::usb_present() ? 1 : 0,
           static_cast<unsigned>(reg1e), have1e ? "" : "(unread)", S.tier,
           static_cast<unsigned>(A.awake_ms[0].load() / 1000), static_cast<unsigned>(A.awake_ms[1].load() / 1000),
           static_cast<unsigned>(A.awake_ms[2].load() / 1000), static_cast<unsigned>(A.awake_ms[3].load() / 1000), static_cast<unsigned>(as / 1000),
           system_lock_ticks(), static_cast<unsigned>(A.syncs.load()), span != 0 ? static_cast<unsigned>((static_cast<uint64_t>(d_aw) * 100) / span) : 100u,
           static_cast<unsigned>(span / 1000));
  S.stats_at_ms = now;
  S.stats_awake_ms = aw;
  S.stats_asleep_ms = as;
}

const char *wake_name(uint32_t by) {
  if (by == 0) return "timer";
  if (by & ML_WAKE_POWER) return "power";
  if (by & ML_WAKE_TOUCH) return "touch";
  return "gpio";
}

// The time since the last sync window: esp_timer, or the minute sleeps since then when that is more (SOURCE.md 41: whether esp_timer counts light sleep is not measured on the device).
uint32_t since_sync_ms(uint32_t now) {
  const uint32_t elapsed = ew_power_elapsed_ms(now, S.sync_ref_ms);
  return elapsed > S.slept_since_sync_ms ? elapsed : S.slept_since_sync_ms;
}

void sync_window_begins(uint32_t now) {
  S.sync_window = true;
  S.redraw_asked = false;
  S.sync_ref_ms = now;
  S.slept_since_sync_ms = 0;
  A.syncs.fetch_add(1, std::memory_order_relaxed);
}

void do_light_sleep(uint32_t timer_ms) {
  radio_down();
  acct_flush(now_ms());
  log_stats("sleep", now_ms());
  uint32_t by = 0, slept_ms = 0;
  // The wake sources while locked are the slider (touch) and the power key; the volume keys and the side key are not wake sources because nothing they do is accepted (ew_system_post_key).
  const int rc = board::light_sleep(ML_WAKE_POWER | ML_WAKE_TOUCH, timer_ms, &by, &slept_ms);
  if (rc == 0 && by == 0 && slept_ms < timer_ms / 2u) {
    slept_ms = timer_ms;   // 計時器叫醒：至少睡了這麼久（esp_timer 沒有算進睡眠時間時的保險，和 slept_in_standby_ms 同一個理由）
  }
  A.asleep_ms.fetch_add(slept_ms, std::memory_order_relaxed);
  if (rc == 0) {
    A.wakes.fetch_add(1, std::memory_order_relaxed);
  }
  S.last_wake_ms = now_ms();
  S.acct_at_ms = S.last_wake_ms;
  S.slept = true;
  S.wake = EW_WAKE_TIMER;
  S.sync_window = false;
  if (rc != 0) {
    radio_up();   // 沒睡成（面板忙、I2C 忙）：Wi-Fi 是我們停的，照舊開回來
    S.sleep_retry_at_ms = now_ms() + kSleepRetryMs;
    return;
  }
  ESP_LOGI(kTag, "woke by %s", wake_name(by));
  if (by == 0) {
    S.slept_in_standby_ms += timer_ms;          // 計時器叫醒：至少睡了這麼久
    S.slept_since_sync_ms += timer_ms;
    if (ew_power_sync_due(&METALIO_POWER, system_sync_mode(), since_sync_ms(S.last_wake_ms))) {
      radio_up();                                // the sync window: Wi-Fi comes up now and the core reconnects at once
      sync_window_begins(S.last_wake_ms);
    }                                            // else a tick wake: the radio stays off, nothing starts it (docs/design/metalio-power.md: a minute tick that brings up the radio is a bug)
    system_timer_wake();                         // the system layer draws the minute of the lock screen (C only)
    return;
  }
  S.wake = EW_WAKE_USER;
  if ((by & ML_WAKE_POWER) != 0) {
    // 電源鍵叫醒：叫醒的那一次按壓，板子層吞掉它的 click（board_keys 的 swallow），所以不會有短按事件；這一下按壓就是「解鎖」，直接交給系統層（沒鎖就什麼都不做）。別的鍵不叫醒，也不解鎖。
    system_power_wake();
  }
  // 觸控（或醒來時已經放開、不明來源）叫醒：什麼都不做。觸控板子層已經開始追蹤叫醒的接觸，第一批點照常進系統層的滑桿判斷；解鎖與否是系統層的事。
  // Wi-Fi 也不開：沒解鎖就 touch_idle_ms 之後回去睡（政策），解鎖了由 power_task 的「沒鎖就開 Wi-Fi」那一步開。
}

// 鎖定開始到現在多久：取 esp_timer 算的與「計時器叫醒睡掉的時間」的較大者（醒來後 esp_timer 有沒有算進睡眠時間要真機確認，SOURCE.md 偏差 41）。
uint32_t standby_ms(uint32_t now, uint32_t lock_since_ms) {
  const uint32_t elapsed = ew_power_elapsed_ms(now, lock_since_ms);
  return elapsed > S.slept_in_standby_ms ? elapsed : S.slept_in_standby_ms;
}

// 深睡（醒來＝重開機；政策只在電量低於 15% 或鎖了超過 8 小時時才叫它，而且鎖定畫面已經先顯示時鐘暫停）：和 light sleep 一樣先關掉到 Hub 的連線、停 Wi-Fi，然後板子層做完剩下的。成功不回來；沒睡成（被拒絕）就恢復 Wi-Fi、過一陣子再試。
void do_deep_sleep(uint32_t standby_ms) {
  ESP_LOGI(kTag, "deep sleep: battery %d%%, locked for %u min, the clock is paused on the lock screen; the power key or a touch wakes it (reboot, and the boot lands on the lock screen)", battery_percent(),
           static_cast<unsigned>(standby_ms / 60000u));
  radio_down();
  board::deep_sleep(ML_WAKE_POWER | ML_WAKE_TOUCH);
  radio_up();
  S.last_wake_ms = now_ms();
  S.slept = true;
  S.sleep_retry_at_ms = now_ms() + kSleepRetryMs;
}

// 低電量檢查（原廠每秒一次）：電壓在 [2500, 3200) mV 且沒在充電才關機。OTA 進行中不檢查（原廠：OTA 畫面在時跳過）。
void check_low_battery(uint32_t now, bool ota) {
  if (ota || static_cast<int32_t>(now - S.next_batt_check_ms) < 0) {
    return;
  }
  S.next_batt_check_ms = now + METALIO_POWER.batt_check_ms;
  const uint32_t mv = board::battery_millivolts();
  if (!ew_power_low_battery(&METALIO_POWER, mv, 0, 0)) {   // 電壓正常（或讀不到）就不用再讀電流
    return;
  }
  int16_t ma = 0;
  const bool known = board::battery_current_ma(&ma);
  if (ew_power_low_battery(&METALIO_POWER, mv, known ? 1 : 0, ma)) {
    low_battery_shutdown(mv);
  }
}

void power_task(void *) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(S.busy_prev ? kBusyPollMs : kTickMs));
    const uint32_t now = now_ms();

    // 0. 鎖定（待機）的唯一擁有者是系統層：這一輪問一次，下面全用這個答案
    uint32_t lock_since = 0;
    const int lock = system_lock_state(&lock_since);
    const bool locked = lock != EW_LOCK_OFF;
    if (!locked) {
      S.wake = EW_WAKE_TIMER;         // 解鎖了：上一次使用者叫醒用完了
      S.slept_in_standby_ms = 0;
      S.sync_window = false;
      radio_up();                     // 沒鎖了而 Wi-Fi 是我們停的（碰螢幕叫醒、沒開 Wi-Fi 就解鎖）：現在開
    } else if (!S.was_locked) {
      S.sync_ref_ms = now;            // the lock begins: the device was online until now, so this counts as the last sync
      S.slept_since_sync_ms = 0;
    }
    S.was_locked = locked;

    // 1. 電源鍵事件（系統專用）：短按是系統層的輸入（鎖或解由它依當下的鎖定狀態決定，這裡不看 locked）；長按（關機）留在這裡
    bool long_press = false;
    int key = 0, code = 0;
    while (board::sys_key_poll(&key, &code)) {
      if (code == ML_KEY_EV_CLICK) {
        system_power_click();
      } else if (code == ML_KEY_EV_LONG) {
        long_press = true;
      }
    }
    const bool ota = ew_compat_ota_active();
    check_low_battery(now, ota);
    if (long_press) {
      if (ota) {
        ESP_LOGI(kTag, "power long press ignored: firmware update in progress");   // 原廠 PowerKey_OnLongPress：OTA 中擋掉
      } else {
        shutdown_now(EW_SHUTDOWN_USER);
      }
    }

    // 2. 政策
    // 2a. 電源紀錄：醒著的時間結算進現在這一層；層變了就換 CPU 頻率；醒著時每 10 分鐘印一行統計
    const uint32_t last_act = board::input_last_activity_ms();
    const bool boot_wake = g_boot_from_deep_sleep && !S.slept;   // 深睡醒來之後、第一次 light sleep 之前：開機落在鎖定畫面，使用者要看得到滑桿
    acct_flush(now);
    S.tier = ew_power_tier(locked ? 1 : 0, (S.wake != EW_WAKE_TIMER || boot_wake) ? 1 : 0, ota ? 1 : 0, S.sync_window ? 1 : 0);
    const int want_mhz = ew_power_cpu_mhz(&METALIO_POWER, S.tier, METALIO_POWER.cpu_mhz_idle_default);
    if (want_mhz != S.cpu_mhz && board::cpu_freq_set(want_mhz) == 0) {
      S.cpu_mhz = want_mhz;
    }
    if (ew_power_elapsed_ms(now, S.stats_at_ms) >= kStatsPeriodMs) {
      log_stats("awake", now);
    }
    ew_power_input in;
    memset(&in, 0, sizeof(in));
    in.profile = &METALIO_POWER;
    in.idle_ms = ew_power_elapsed_ms(now, last_act);   // 輸入 task 可能在 now 之後才更新時間戳：不能讓差值繞成 4294967 秒（v0.2.6 真機被踢進待機）
    in.since_wake_ms = (S.slept || g_boot_from_deep_sleep) ? ew_power_elapsed_ms(now, S.last_wake_ms) : EW_POWER_NEVER_SLEPT;   // 深睡開機：從開機算（last_wake_ms 是 0）
    in.standby_min = system_standby_min();   // 系統設定「省電 › 待機時間」（T9）
    in.on_usb = board::usb_present() ? 1 : 0;
    in.ota_active = ota ? 1 : 0;
    in.keep_awake = system_keep_awake();   // 前景 app 的 sys.app.keep_awake（最多 600 秒，到期或離開前景自動取消）
    in.in_standby = locked ? 1 : 0;
    in.lock_ready = lock == EW_LOCK_ON ? 1 : 0;   // 鎖定畫面還沒畫好（請求中）不能睡
    in.wake = boot_wake ? EW_WAKE_BOOT : S.wake;
    in.hub_settled = (S.slept && g_node != nullptr && node_hub_settled(g_node)) ? 1 : 0;
    in.screen_busy = system_busy();   // the minute is not drawn yet, or the redraw after a sync window, or input: not yet
    in.sync_window = S.sync_window ? 1 : 0;
    in.lock_redrawn = S.redraw_asked ? 1 : 0;
    int64_t epoch_ms = 0;
    in.ms_to_minute = clock_main_epoch_ms(&epoch_ms) == 0 ? ew_power_ms_to_minute(&METALIO_POWER, epoch_ms) : EW_POWER_NO_CLOCK;
    in.standby_ms = locked ? standby_ms(now, lock_since) : 0;
    in.sync_mode = system_sync_mode();   // 系統設定「省電 › 同步」
    in.battery_pct = locked ? battery_percent() : -1;   // only the standby decisions (deep sleep) read it
    in.clock_paused = locked ? system_lock_clock_paused() : 0;
    const ew_power_decision d = ew_power_next(&in);
    S.busy_prev = in.screen_busy != 0 && locked;
    if (d.action != EW_POWER_MODEM_SLEEP) {
      board::modem_sleep(false);   // automatic light sleep is only for the locked device with the sync mode LIVE; in use, or any other decision, the CPU runs as usual (touch is an interrupt, not a wake source)
    }
    if (d.action == EW_POWER_ENTER_STANDBY && static_cast<int32_t>(now - S.standby_retry_at_ms) >= 0) {
      S.standby_retry_at_ms = now + kStandbyRetryMs;
      system_request_lock();   // 閒置鎖定：畫面換成待機頁（時鐘、日期、小工具快照）。系統層記下，下一輪 system_lock_state 就不是「沒鎖」，不會重複請求
      ESP_LOGI(kTag, "standby enter (idle %u s, usb %d)", static_cast<unsigned>(in.idle_ms / 1000), in.on_usb);
    } else if (d.action == EW_POWER_END_SYNC) {
      S.redraw_asked = true;
      system_lock_redraw();   // the sync window is over: the lock screen is drawn again from what it brought (nothing is drawn when nothing changed); the next look finds the system busy, then it sleeps
    } else if (d.action == EW_POWER_PAUSE_CLOCK || d.action == EW_POWER_RESUME_CLOCK) {
      system_lock_pause_clock(d.action == EW_POWER_PAUSE_CLOCK ? 1 : 0);   // before a deep sleep the lock screen says the clock is stopped (--:--); the next look finds the system busy, then the sleep
    } else if (d.action == EW_POWER_MODEM_SLEEP) {
      radio_up();                  // LIVE keeps the link: nothing in this mode stops Wi-Fi (a minute tick never reconnects, there is nothing to reconnect)
#if CONFIG_METALIO_LIGHT_SLEEP
      board::modem_sleep(true);
#endif
    } else if (d.action == EW_POWER_LIGHT_SLEEP) {
#if CONFIG_METALIO_LIGHT_SLEEP
      if (static_cast<int32_t>(now - S.sleep_retry_at_ms) >= 0) {
        do_light_sleep(d.timer_ms);
      }
#endif
    } else if (d.action == EW_POWER_DEEP_SLEEP) {
      if (static_cast<int32_t>(now - S.sleep_retry_at_ms) >= 0) {
        do_deep_sleep(in.standby_ms);
      }
    }
  }
}

}  // namespace

bool power_main_radio_off(void) { return g_wifi_off.load(); }

int power_main_ota_gate(void *, char *why, size_t cap) {
  const int pct = battery_percent();
  if (ew_power_ota_allowed(&METALIO_POWER, pct, board::usb_present() ? 1 : 0)) {
    return 0;
  }
  snprintf(why, cap, "battery %d%%, an update needs more than %u%% or USB power", pct, static_cast<unsigned>(METALIO_POWER.ota_min_batt_pct));
  return -1;
}

void power_main_counters(node_power_record *out) {
  const uint32_t mv = board::battery_millivolts();
  out->mv = mv;
  out->pct = ml_battery_pct(mv);
  out->vbus = mv != 0 ? (board::usb_present() ? 1 : 0) : -1;
  for (int i = 0; i < 4; ++i) {
    out->awake_ms[i] = A.awake_ms[i].load(std::memory_order_relaxed);
  }
  out->asleep_ms = A.asleep_ms.load(std::memory_order_relaxed);
  out->ticks = system_lock_ticks();   // the minute ticks of the lock screen (T0)
  out->syncs = A.syncs.load(std::memory_order_relaxed);
  out->wakes = A.wakes.load(std::memory_order_relaxed);
  out->wifi_ms = A.wifi_ms.load(std::memory_order_relaxed) + (g_wifi_off.load() ? 0u : ew_power_elapsed_ms(now_ms(), g_wifi_on_at.load()));
}

void power_main_record(node_power_record *out) {
  power_main_counters(out);
  system_latency_take(&out->lat);     // 互動延遲：自上一次成功回報以來的直方圖（送出之後 node 核心呼叫 power_record_sent，app_main 轉給 system_latency_commit）
}

void power_main_start(const node_board *board, node *n, void (*drop_link)(void), void (*nudge_reconnect)(void)) {
  g_board = board;
  g_node = n;
  g_drop_link = drop_link;
  g_nudge = nudge_reconnect;
  S.sleep_retry_at_ms = 0;
  g_boot_from_deep_sleep = esp_reset_reason() == ESP_RST_DEEPSLEEP;
  S.last_wake_ms = 0;   // 深睡開機：醒來窗口從開機（esp_timer 的 0）算
  S.acct_at_ms = now_ms();
  S.stats_at_ms = S.acct_at_ms;
  if (xTaskCreate(power_task, "power", kStackBytes, nullptr, 4, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "power task not started: no standby, no light sleep, no power-key shutdown");
    return;
  }
  ESP_LOGI(kTag, "power policy ready: standby after %u min idle (system setting), sync mode %d (system setting; 0 live, 1 every 15 min, 2 hourly; the sync window ends when the Hub says nothing more is queued, cap %u ms), light sleep %s, deep sleep only below %u%% battery or after %u h locked (clock paused first), low-battery shutdown below %u mV, power key long press %u ms, internal RAM free %u",
           static_cast<unsigned>(system_standby_min()), system_sync_mode(), static_cast<unsigned>(METALIO_POWER.sync_cap_ms), CONFIG_METALIO_LIGHT_SLEEP ? "on" : "off",
           static_cast<unsigned>(METALIO_POWER.deep_batt_pct), static_cast<unsigned>(METALIO_POWER.deep_idle_ms / 3600000u),
           static_cast<unsigned>(METALIO_POWER.batt_shutdown_mv), static_cast<unsigned>(ML_PWR_LONG_MS),
           static_cast<unsigned>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)));   // 全部任務合併後不得低於 60 KB（計畫的「大東西放 PSRAM」）
}
