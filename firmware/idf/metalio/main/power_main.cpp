// 電源迴圈。見 power_main.h。規則在 firmware/ew_system/power_policy.c（可攜純函式，主機上測）；這裡只負責接硬體。
// 每一個等待都有上限；light sleep 前後的硬體順序在板子層 board::light_sleep、關機序列在 board::power_off_*（逐項對照原廠，偏差見 SOURCE.md）。
#include "power_main.h"

#include <cstdio>
#include <cstring>

#include "board_display.hpp"
#include "board_keys.hpp"
#include "board_power.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "ew_compat.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "power_policy.h"
#include "system_main.h"   // 進／出待機頁、待機頁的時鐘（T8）
#include "sdkconfig.h"
#include "weave_contract.h"

namespace {

constexpr const char *kTag = "power";
constexpr int kTickMs = 250;
constexpr int kStackBytes = 8192;   // 關機時在這個 task 裡跑場景渲染器
constexpr int kLinkDropMs = 500;                // 叫連線關掉後，等核心結束這一輪的時間（有上限）
constexpr uint32_t kSleepRetryMs = 5000;        // light sleep 進不去之後多久再試
constexpr uint32_t kShutdownLockMs = 30000;     // 等面板刷完（和 board_display 的上限一致）
constexpr uint32_t kStandbyMin = CONFIG_METALIO_STANDBY_MIN;   // 系統設定（T9）之前的固定值

const node_board *g_board = nullptr;
void (*g_drop_link)(void) = nullptr;

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

// ---- Wi-Fi：light sleep 前停、醒來重連（原廠 PauseForLp／ResumeFromLp 同樣做法；只 stop／start，不 deinit、不毀 netif）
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

// ---- 簡易關機畫面（T10 換成動態的）：內建 ASCII 字級的 POWER OFF 與電量。放在自己的緩衝（PSRAM），不動節點的 framebuffer。
void draw_power_off(const char *battery_line) {
  if (g_board == nullptr) {
    return;
  }
  const int W = g_board->scene.width, H = g_board->scene.height;
  uint8_t *fb = static_cast<uint8_t *>(heap_caps_malloc(static_cast<size_t>(W) * static_cast<size_t>(H), MALLOC_CAP_SPIRAM));
  if (fb == nullptr) {
    ESP_LOGW(kTag, "no PSRAM for the power-off screen; powering off without it");
    return;
  }
  weave_element els[2];
  memset(els, 0, sizeof(els));
  const char *lines[2] = {"POWER OFF", battery_line};
  const char *tiers[2] = {"large", "medium"};
  const int advance[2] = {28, 14};   // 內建字型每字的寬（large 28、medium 14），置中用
  for (int i = 0; i < 2; ++i) {
    const int len = static_cast<int>(strlen(lines[i]));
    els[i].kind = WEAVE_ELEM_TEXT;
    els[i].has = WEAVE_HAS_X | WEAVE_HAS_Y;
    els[i].x = (W - len * advance[i]) / 2;
    els[i].y = H / 2 - 40 + i * 64;
    els[i].color = "black";
    els[i].text = lines[i];
    els[i].text_len = static_cast<uint32_t>(len);
    els[i].tier = tiers[i];
  }
  weave_scene sc = {"white", els, 2};
  const weave_status st = weave_render(&g_board->scene, &sc, fb, static_cast<size_t>(W) * static_cast<size_t>(H));
  if (st.code != WEAVE_OK) {
    ESP_LOGW(kTag, "power-off screen rejected by the scene renderer: %s", weave_code_name(st.code));
    heap_caps_free(fb);
    return;
  }
  if (board::display_acquire(kShutdownLockMs)) {
    board::Present p;
    p.w = W;
    p.h = H;   // partial＝false：整頁（關機畫面要一次洗乾淨，原廠 EpdShutdownFullFb）
    p.standby = true;   // 原廠 FullRefreshBothSame(…, SSD1677_EPAPER_REFRESH_STANDBY)：和一般整頁同一個命令
    const int rc = board::display_present(fb, W, H, g_board->scene.palette, g_board->scene.palette_count, &p);
    ESP_LOGI(kTag, "power-off screen %s", rc == 0 ? "shown" : "FAILED");
    board::display_release();
  } else {
    ESP_LOGW(kTag, "panel still busy after %u ms; powering off without the screen", static_cast<unsigned>(kShutdownLockMs));
  }
  heap_caps_free(fb);
}

[[noreturn]] void shutdown_now() {
  ESP_LOGW(kTag, "power key held: powering off");
  board::power_off_prepare();   // 原廠順序：觸控先睡、PA 關、軌保持；然後才畫關機畫面
  char line[24];
  const uint32_t mv = board::battery_millivolts();
  if (mv != 0) {
    snprintf(line, sizeof(line), "BATTERY %d%%", ml_bq27220_soc(static_cast<uint16_t>(mv)));
  } else {
    snprintf(line, sizeof(line), "BATTERY ?");
  }
  draw_power_off(line);
  board::display_freeze();   // 之後 Hub 推來的畫面不能蓋掉它（原廠 freeze_updates）
  board::power_off_now();
}

struct State {
  bool in_standby = false;
  uint32_t standby_enter_ms = 0;
  uint32_t last_wake_ms = 0;
  bool slept = false;            // 睡過至少一次（since_wake 才有意義）
  uint32_t sleep_retry_at_ms = 0;
  bool power_down_in_standby = false;   // 這一次電源鍵按壓是在待機中開始的：它的 click 只是「叫醒」，不再算「進待機」
} S;

const char *wake_name(uint32_t by) {
  if (by == 0) return "timer";
  if (by & ML_WAKE_POWER) return "power";
  if (by & ML_WAKE_TOUCH) return "touch";
  if (by & ML_WAKE_EXP) return "volume";
  if (by & ML_WAKE_SIDE) return "side";
  return "gpio";
}

void do_light_sleep(uint32_t timer_s) {
  if (g_drop_link != nullptr) {
    g_drop_link();
    vTaskDelay(pdMS_TO_TICKS(kLinkDropMs));
  }
  wifi_pause();
  uint32_t by = 0;
  const int rc = board::light_sleep(ML_WAKE_POWER | ML_WAKE_TOUCH | ML_WAKE_EXP | ML_WAKE_SIDE, timer_s, &by);
  wifi_resume();
  S.last_wake_ms = now_ms();
  S.slept = true;
  if (rc != 0) {
    S.sleep_retry_at_ms = now_ms() + kSleepRetryMs;
    return;
  }
  ESP_LOGI(kTag, "woke by %s", wake_name(by));
  if (by == 0) {
    system_timer_wake();   // 計時器醒來：待機頁重畫時鐘（每 10 分鐘一次）
  }
  if (by != 0) {
    S.in_standby = false;   // 人叫醒的：離開待機（輸入活動已經由板子層記下）
    // 待機頁：系統層自己看到那一下觸控或按鍵就離開並吃掉它；這裡等 300 ms 才補一次「離開」，是保險（叫醒的那一下若沒有產生事件，不會卡在待機頁）。
    // 先等是為了順序：太早叫會比那一下接觸先到，接觸就漏給 app。系統層已經離開時這一次什麼都不做。
    vTaskDelay(pdMS_TO_TICKS(300));
    system_standby(0);
    ESP_LOGI(kTag, "standby exit (woken by %s)", wake_name(by));
  }
}

void power_task(void *) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(kTickMs));
    const uint32_t now = now_ms();

    // 1. 電源鍵事件（系統專用）
    bool click = false, long_press = false;
    int key = 0, code = 0;
    while (board::sys_key_poll(&key, &code)) {
      if (code == ML_KEY_EV_DOWN) {
        S.power_down_in_standby = S.in_standby;
      } else if (code == ML_KEY_EV_CLICK) {
        if (S.power_down_in_standby) {
          S.power_down_in_standby = false;   // 待機中按下的那一次：只是叫醒（下面的「有新輸入就離開待機」處理掉），不算「進待機」
          system_standby(0);                 // 電源鍵不經系統層的輸入路徑（只給電源政策），待機頁要靠這裡叫它回到原來那一頁
        } else {
          click = true;
        }
      } else if (code == ML_KEY_EV_LONG) {
        long_press = true;
      }
    }
    const bool ota = ew_compat_ota_active();
    if (long_press) {
      if (ota) {
        ESP_LOGI(kTag, "power long press ignored: firmware update in progress");   // 原廠 PowerKey_OnLongPress：OTA 中擋掉
      } else {
        shutdown_now();
      }
    }

    // 2. 有新的輸入就離開待機
    const uint32_t last_act = board::input_last_activity_ms();
    if (S.in_standby && static_cast<int32_t>(last_act - S.standby_enter_ms) > 0) {
      S.in_standby = false;
      ESP_LOGI(kTag, "standby exit (input)");
    }

    // 3. 政策
    ew_power_input in;
    memset(&in, 0, sizeof(in));
    in.idle_ms = now - last_act;
    in.since_wake_ms = S.slept ? now - S.last_wake_ms : EW_POWER_NEVER_SLEPT;
    in.standby_min = kStandbyMin;
    in.on_usb = board::usb_present() ? 1 : 0;
    in.ota_active = ota ? 1 : 0;
    in.keep_awake = 0;   // 前景 app 要求保持清醒：T7 的系統層接上
    in.in_standby = S.in_standby ? 1 : 0;
    in.power_click = click ? 1 : 0;
    const ew_power_decision d = ew_power_next(&in);
    if (d.action == EW_POWER_ENTER_STANDBY) {
      S.in_standby = true;
      S.standby_enter_ms = now;
      system_standby(1);   // 畫面換成待機頁（時鐘、日期、小工具快照）
      ESP_LOGI(kTag, "standby enter (idle %u s, power click %d, usb %d)", static_cast<unsigned>(in.idle_ms / 1000), click ? 1 : 0, in.on_usb);
    } else if (d.action == EW_POWER_LIGHT_SLEEP) {
#if CONFIG_METALIO_LIGHT_SLEEP
      if (static_cast<int32_t>(now - S.sleep_retry_at_ms) >= 0) {
        do_light_sleep(d.timer_s);
      }
#endif
    }
  }
}

}  // namespace

void power_main_start(const node_board *board, void (*drop_link)(void)) {
  g_board = board;
  g_drop_link = drop_link;
  S.sleep_retry_at_ms = 0;
  if (xTaskCreate(power_task, "power", kStackBytes, nullptr, 4, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "power task not started: no standby, no light sleep, no power-key shutdown");
    return;
  }
  ESP_LOGI(kTag, "power policy ready: standby after %u min idle, light sleep %s, power key long press %u ms, internal RAM free %u", static_cast<unsigned>(kStandbyMin),
           CONFIG_METALIO_LIGHT_SLEEP ? "on" : "off", static_cast<unsigned>(ML_PWR_LONG_MS),
           static_cast<unsigned>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)));   // 全部任務合併後不得低於 60 KB（計畫的「大東西放 PSRAM」）
}
