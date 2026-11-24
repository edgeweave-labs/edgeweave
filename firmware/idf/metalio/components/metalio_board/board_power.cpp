// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// 上電順序與電源相關的周邊。順序照原廠建構子 MetalioEInk4Board()（metalio_e_ink_4_board.cc）：
//   I2C 匯流排 → TCA9555（電源腳、PA 關、USB 路徑、觸控重置）→ 震動馬達 → BQ27220 → （SC7A20H、PCF8563：這一波不用）→ CX25601N → （藍牙音訊 UART：不用）→ SD 卡 DAT3。
// 其後 app_main 接著 display_init（SSD1677）→ touch_init（CST816S）→ keys_init，和原廠順序一致。
// 一定要在最前面：TCA9555 P0.0（USB_MUX_SEL）拉高，否則下次燒不了錄；它在 tca_begin 的第一個寫入（輸出鎖存）裡就是高。
#include "board_power.hpp"

#include "board_display.hpp"
#include "board_i2c.hpp"
#include "board_keys.hpp"
#include "board_touch.hpp"
#include "charger.hpp"
#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "esp_log.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/rtc_io.h"
#include "driver/usb_serial_jtag.h"
#include <cstdio>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_pins.h"
#include "sdkconfig.h"
#include "tca9555.hpp"
#if CONFIG_PM_ENABLE
#include "esp_pm.h"
#endif

namespace board {
namespace {

constexpr const char *kTag = "power";

// TCA9555 的第一個寫入（輸出鎖存）：USB_MUX_SEL、MAIN_PWR、SCREEN_SOCKET_PWR、TOUCH_RST、PWR_KEY_PULSE 高，PA、PA_SWITCH 低，其餘高（上電預設）。
constexpr uint16_t kTcaOutInit = static_cast<uint16_t>(0xFFFFu & ~(ML_EXP_PA | ML_EXP_PA_SWITCH));
// 方向：輸出位元（0x0a73）清成 0，其餘（含音量鍵、ACCEL_INT、沒用到的腳）維持輸入。對應原廠開機 log 的 out=0x0a73 in=0x1180。
constexpr uint16_t kTcaDirInit = static_cast<uint16_t>(0xFFFFu & ~ML_EXP_OUT_MASK);

// ---- BQ27220（原廠 bq27220_gauge.cc：只讀電壓與電流暫存器，不用晶片的 SOC）
constexpr uint8_t kRegVoltage = 0x08;   // mV
constexpr uint8_t kRegCurrent = 0x0C;   // int16 mA（+ 充電／- 放電）
constexpr uint32_t kGaugeSpeedHz = 400000;
constexpr int kGaugeTimeoutMs = 50;
constexpr int kGaugeProbeMs = 50;
constexpr int64_t kGaugeRetryUs = 10LL * 1000 * 1000;  // 原廠：沒掛上時約每 10 秒重試一次

i2c_master_dev_handle_t g_gauge = nullptr;
SemaphoreHandle_t g_gauge_lock = nullptr;  // 電量計由節點主迴圈與充電維護任務共用
int64_t g_gauge_try_us = -kGaugeRetryUs;
unsigned g_gauge_errs = 0;

bool gauge_begin() {
  if (g_gauge != nullptr) {
    return true;
  }
  i2c_master_bus_handle_t bus = i2c_bus();
  if (bus == nullptr) {
    return false;
  }
  g_gauge_try_us = esp_timer_get_time();
  if (i2c_probe_gated(bus, ML_I2C_ADDR_BQ27220, kGaugeProbeMs) != ESP_OK) {
    static bool warned = false;
    if (!warned) {
      warned = true;
      ESP_LOGW(kTag, "BQ27220 @0x%02x did not answer; battery level unavailable (will retry every 10 s)", ML_I2C_ADDR_BQ27220);
    }
    return false;
  }
  i2c_device_config_t cfg = {};
  cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  cfg.device_address = ML_I2C_ADDR_BQ27220;
  cfg.scl_speed_hz = kGaugeSpeedHz;
  if (i2c_master_bus_add_device(bus, &cfg, &g_gauge) != ESP_OK) {
    g_gauge = nullptr;
    return false;
  }
  return true;
}

// 讀一個 16 位元暫存器。單次逾時的重試在 i2c_txrx 裡（SOURCE.md 偏差 21），這裡只管最後的結果。
bool gauge_read_u16(uint8_t reg, uint16_t *out) {
  if (g_gauge_lock != nullptr) {
    xSemaphoreTake(g_gauge_lock, portMAX_DELAY);
  }
  bool ok = false;
  if (g_gauge != nullptr || ((esp_timer_get_time() - g_gauge_try_us) >= kGaugeRetryUs && gauge_begin())) {
    uint8_t buf[2] = {0, 0};
    const esp_err_t e = i2c_note(i2c_txrx(g_gauge, &reg, 1, buf, sizeof(buf), kGaugeTimeoutMs));   // 重試之後的結果才報給匯流排恢復計數
    if (e != ESP_OK) {
      if (++g_gauge_errs % 10 == 1) {
        ESP_LOGW(kTag, "BQ27220 read reg 0x%02x failed: %s (consecutive %u)", reg, esp_err_to_name(e), g_gauge_errs);
      }
    } else {
      g_gauge_errs = 0;
      *out = static_cast<uint16_t>(buf[0] | (buf[1] << 8));
      ok = true;
    }
  }
  if (g_gauge_lock != nullptr) {
    xSemaphoreGive(g_gauge_lock);
  }
  return ok;
}


// ---- 外部供電
constexpr int64_t kUsbCacheUs = 1000LL * 1000;

// ---- 關機（原廠 power_hw.cc:342-384）
constexpr int kPulseHalfMs = 100;                // 原廠 kPulseHalfMs
constexpr int64_t kPulseGiveUpMs = 10 * 1000;    // 偏差：USB 供電切不掉時 10 秒後停止（原廠無限迴圈）
bool g_off_prepared = false;

// ---- light sleep
constexpr uint32_t kSleepTimerMaxMs = 3600u * 1000u;
constexpr int kDisplayLockMs = 30000;            // 等面板刷完（整頁最久 10 秒、重新初始化 3 秒）
constexpr int kI2cQuiesceMs = 500;               // 等 I2C 閘門（單筆交易最久 100 ms）
constexpr int kUartDrainMs = 20;

uint32_t levels_low(uint32_t want) {
  uint32_t low = 0;
  if (gpio_get_level(static_cast<gpio_num_t>(ML_PIN_POWER)) == 0) low |= ML_WAKE_POWER;
  if (gpio_get_level(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT)) == 0) low |= ML_WAKE_TOUCH;
  if (gpio_get_level(static_cast<gpio_num_t>(ML_PIN_EXP_INT)) == 0) low |= ML_WAKE_EXP;
  if (gpio_get_level(static_cast<gpio_num_t>(ML_PIN_BOOT)) == 0) low |= ML_WAKE_SIDE;
  if (gpio_get_level(static_cast<gpio_num_t>(ML_PIN_EPD_BUSY)) == 0) low |= ML_WAKE_BUSY;   // the panel is idle
  return low & want;
}

int wake_gpio_of(uint32_t bit) {
  switch (bit) {
    case ML_WAKE_POWER: return ML_PIN_POWER;
    case ML_WAKE_TOUCH: return ML_PIN_TOUCH_INT;
    case ML_WAKE_EXP: return ML_PIN_EXP_INT;
    case ML_WAKE_BUSY: return ML_PIN_EPD_BUSY;
    default: return ML_PIN_BOOT;
  }
}

constexpr uint32_t kWakeBits[] = {ML_WAKE_POWER, ML_WAKE_TOUCH, ML_WAKE_EXP, ML_WAKE_SIDE, ML_WAKE_BUSY};

// ---- 震動馬達（原廠 metalio_vibe.cc）
constexpr int kVibeDefaultMs = 35;  // 原廠 VIBRATION_MOTOR_PULSE_MS
esp_timer_handle_t g_vibe_timer = nullptr;

void vibe_off(void *) { gpio_set_level(static_cast<gpio_num_t>(ML_PIN_VIBE), 0); }

void vibe_init() {
  gpio_config_t io = {};
  io.pin_bit_mask = 1ULL << ML_PIN_VIBE;
  io.mode = GPIO_MODE_OUTPUT;
  io.pull_up_en = GPIO_PULLUP_DISABLE;
  io.pull_down_en = GPIO_PULLDOWN_DISABLE;
  io.intr_type = GPIO_INTR_DISABLE;
  if (gpio_config(&io) != ESP_OK) {
    ESP_LOGW(kTag, "vibe motor GPIO%d config failed", ML_PIN_VIBE);
    return;
  }
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_VIBE), 0);
  gpio_sleep_sel_dis(static_cast<gpio_num_t>(ML_PIN_VIBE));  // 原廠：淺睡不接管此腳
  esp_timer_create_args_t args = {};
  args.callback = &vibe_off;
  args.dispatch_method = ESP_TIMER_TASK;
  args.name = "vibe_off";
  args.skip_unhandled_events = true;
  if (esp_timer_create(&args, &g_vibe_timer) != ESP_OK) {
    g_vibe_timer = nullptr;
    ESP_LOGW(kTag, "vibe timer create failed");
    return;
  }
  ESP_LOGI(kTag, "vibe motor ready GPIO%d pulse=%dms", ML_PIN_VIBE, kVibeDefaultMs);
}

// 原廠 metalio_touch.c metalio_touch_hw_reset_power_on：RST 低 10 ms（Tpr≥5ms）→ 高 120 ms（Tron≥100ms）
void touch_reset_power_on() {
  tca_set(ML_EXP_TOUCH_RST, false);
  vTaskDelay(pdMS_TO_TICKS(10));
  tca_set(ML_EXP_TOUCH_RST, true);
  vTaskDelay(pdMS_TO_TICKS(120));
}

}  // namespace

bool power_init() {
  // 從深睡醒來＝重開機（T10 的閒置深睡，以及關機脈衝切不掉時的 USB 退路）：睡前 gpio_hold_en 鎖住的腳（EPD_RST）在重開機後仍然被鎖，
  // 要放開，面板的重置脈衝才打得出去。冷開機時放開一個沒鎖的腳是無害的。
  gpio_hold_dis(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  gpio_deep_sleep_hold_dis();
  const esp_sleep_wakeup_cause_t boot_cause = esp_sleep_get_wakeup_cause();
  if (boot_cause != ESP_SLEEP_WAKEUP_UNDEFINED) {
    ESP_LOGI(kTag, "boot after deep sleep: cause=%d ext1_pins=0x%x", static_cast<int>(boot_cause), static_cast<unsigned>(esp_sleep_get_ext1_wakeup_status()));
  }
  g_gauge_lock = xSemaphoreCreateMutex();
  const bool bus_ok = i2c_open();
  bool exp_ok = false;
  if (bus_ok) {
    // 第一個 TCA9555 寫入就是輸出鎖存 kTcaOutInit（USB_MUX_SEL＝高）。原廠失敗時重建匯流排再試一次（metalio_io_expander.cc）。
    exp_ok = tca_begin(i2c_bus(), kTcaOutInit, kTcaDirInit);
    if (!exp_ok) {
      ESP_LOGW(kTag, "TCA9555 begin failed, recreating the I2C bus and retrying once");
      i2c_open();
      vTaskDelay(pdMS_TO_TICKS(50));
      exp_ok = tca_begin(i2c_bus(), kTcaOutInit, kTcaDirInit);
    }
  }
  if (exp_ok) {
    // 原廠 MetalioIoExpander_Init 的逐項設定（先開總電源，再開屏幕卡座供電；功放路由給 ESP32、PA 關；PWR_KEY 空閒高；USB 走燒錄／除錯）。
    // 輸出鎖存已經在 tca_begin 寫成同樣的終態，這裡照原廠順序再寫一遍（無害）。
    tca_set(ML_EXP_MAIN_PWR, true);
    tca_set(ML_EXP_SCREEN_SOCKET_PWR, true);
    tca_set(ML_EXP_PA_SWITCH, false);
    tca_set(ML_EXP_PA, false);
    tca_set(ML_EXP_PWR_KEY_PULSE, true);
    tca_set(ML_EXP_USB_MUX_SEL, true);
    touch_reset_power_on();
    gpio_config_t int_cfg = {};
    int_cfg.pin_bit_mask = 1ULL << ML_PIN_EXP_INT;
    int_cfg.mode = GPIO_MODE_INPUT;
    int_cfg.pull_up_en = GPIO_PULLUP_ENABLE;
    int_cfg.pull_down_en = GPIO_PULLDOWN_DISABLE;
    int_cfg.intr_type = GPIO_INTR_DISABLE;
    gpio_config(&int_cfg);
    ESP_LOGI(kTag, "MAIN_PWR + SCREEN_SOCKET_PWR on; PA off; USB_MUX=flash; TP_RST L->H; PWR_KEY=H");
  } else {
    ESP_LOGE(kTag, "no IO expander: power rails stay at the hardware defaults, touch reset skipped");
  }
  vibe_init();
  gauge_begin();   // 失敗不崩潰：battery_millivolts 內會節流重試
  if (bus_ok) {
    charger_init(i2c_bus(), CONFIG_METALIO_CHARGE_ICHG_MA);
  }
  // microSD 的 DAT3／CD 必須為高，否則卡容易進 SPI 模式；GPIO46 只能輸入，用內部上拉（原廠 MetalioPeriph_InitSdCard）。這一波不掛載 SD。
  gpio_config_t dat3 = {};
  dat3.pin_bit_mask = 1ULL << ML_PIN_SD_DAT3;
  dat3.mode = GPIO_MODE_INPUT;
  dat3.pull_up_en = GPIO_PULLUP_ENABLE;
  dat3.pull_down_en = GPIO_PULLDOWN_DISABLE;
  dat3.intr_type = GPIO_INTR_DISABLE;
  if (gpio_config(&dat3) != ESP_OK) {
    ESP_LOGW(kTag, "SD DAT3/CD GPIO%d pull-up config failed", ML_PIN_SD_DAT3);
  }
  return exp_ok;
}

bool expander_present() { return tca_ready(); }
bool gauge_present() { return g_gauge != nullptr; }

uint32_t battery_millivolts() {
  uint16_t mv = 0;
  return gauge_read_u16(kRegVoltage, &mv) ? mv : 0u;
}

bool battery_current_ma(int16_t *ma) {
  uint16_t raw = 0;
  if (ma == nullptr || !gauge_read_u16(kRegCurrent, &raw)) {
    return false;
  }
  *ma = static_cast<int16_t>(raw);
  return true;
}

bool usb_present() {
  // 唯一的判斷（偏差 51）：證據收齊交給純函式 ml_usb_step。證據讀取一秒內共用（電源迴圈每 250 ms 問一次，另外還有統計 log 與 check-in 的電源紀錄）。
  static ml_usb usb;
  static bool inited = false, last = true;
  static int64_t at_us = -kUsbCacheUs;
  static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
  const int64_t now = esp_timer_get_time();
  if (now - at_us < kUsbCacheUs && inited) {
    return last;
  }
  at_us = now;
  uint8_t vbus = 0, chg = 0;
  const int vbus_ev = charger_vbus_stat(&vbus) ? static_cast<int>(vbus) : -1;
  const int chg_ev = charger_chg_stat(&chg) ? static_cast<int>(chg) : -1;
  const int host = usb_serial_jtag_is_connected() ? 1 : 0;
  portENTER_CRITICAL(&mux);
  if (!inited) {
    ml_usb_init(&usb);
    inited = true;
  }
  last = ml_usb_step(&usb, static_cast<uint32_t>(now / 1000), vbus_ev, chg_ev, host) != 0;
  const bool result = last;
  portEXIT_CRITICAL(&mux);
  return result;
}

namespace {
int g_cpu_mhz = 240;            // the frequency last asked for (the factory default until the power loop sets one)
bool g_auto_sleep = false;      // automatic light sleep is on (modem_sleep); cpu_freq_set is the factory call and turns it off, the next modem_sleep(true) turns it on again
}  // namespace

int cpu_freq_set(int mhz) {
#if CONFIG_PM_ENABLE
  if (mhz < 10) {
    mhz = 10;
  }
  esp_pm_config_t cfg = {};
  cfg.max_freq_mhz = mhz;
  cfg.min_freq_mhz = mhz;
  cfg.light_sleep_enable = false;
  const esp_err_t err = esp_pm_configure(&cfg);
  if (err == ESP_OK) {
    g_cpu_mhz = mhz;
    g_auto_sleep = false;   // the factory call above is "no auto light sleep"; modem_sleep(true) asks for it again
  }
  ESP_LOGI(kTag, "cpu %d MHz (fixed, no auto light sleep): %s", mhz, esp_err_to_name(err));
  return err == ESP_OK ? 0 : -1;
#else
  (void)mhz;
  return -1;
#endif
}

int modem_sleep(bool on) {
#if CONFIG_PM_ENABLE
  if (on == g_auto_sleep) {
    return 0;
  }
  const gpio_num_t pwr = static_cast<gpio_num_t>(ML_PIN_POWER);
  if (on) {
    if (levels_low(ML_WAKE_POWER) != 0) {
      return -1;   // the power key is held: that is an input not handled yet, a level wake source would wake at once
    }
    // The power key is polled by the key task (no interrupt handler on its pin), so a level wake source costs nothing while the CPU is awake. The touch INT is not armed: its pin has an
    // interrupt handler, and the level type of a wake source would fire it without end while the finger is down; the touch is seen at the next wake of the radio (a beacon), see SOURCE.md 59.
    if (gpio_wakeup_enable(pwr, GPIO_INTR_LOW_LEVEL) != ESP_OK) {
      return -1;
    }
    esp_sleep_enable_gpio_wakeup();
  }
  esp_pm_config_t cfg = {};
  cfg.max_freq_mhz = g_cpu_mhz;
  cfg.min_freq_mhz = g_cpu_mhz;
  cfg.light_sleep_enable = on;
  const esp_err_t err = esp_pm_configure(&cfg);
  if (err != ESP_OK) {
    ESP_LOGW(kTag, "automatic light sleep %s: %s", on ? "on failed" : "off failed", esp_err_to_name(err));
    if (on) {
      gpio_wakeup_disable(pwr);
    }
    return -1;
  }
  g_auto_sleep = on;
  if (!on) {
    gpio_wakeup_disable(pwr);
    esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_GPIO);
  }
  ESP_LOGI(kTag, "automatic light sleep %s (Wi-Fi modem sleep keeps the link)", on ? "on" : "off");
  return 0;
#else
  return on ? -1 : 0;
#endif
}

namespace {

// One light sleep (the sequence of the factory, SOURCE.md 22), for two callers: the standby sleep (light_sleep) and the wait for the panel (busy_sleep, SOURCE.md 53).
// panel_wait = true: the caller already holds the panel lock and is inside a refresh; nothing is logged and the serial output is not drained (a refresh is the one place where every millisecond awake counts),
// the wake of the panel's BUSY line is not a person (the touch task is not told), and "not slept" is an error (-1) so the caller polls instead of spinning on a sleep that does not happen.
int sleep_core(uint32_t wake_mask, uint32_t timer_ms, uint32_t *woke_by, uint32_t *slept_ms_out, bool panel_wait) {
  if (slept_ms_out != nullptr) {
    *slept_ms_out = 0;
  }
  uint32_t dummy = 0;
  if (woke_by == nullptr) {
    woke_by = &dummy;
  }
  *woke_by = 0;
  wake_mask &= ML_WAKE_POWER | ML_WAKE_TOUCH | ML_WAKE_EXP | ML_WAKE_SIDE | ML_WAKE_BUSY;
  if (timer_ms < 1) timer_ms = 1;
  if (timer_ms > kSleepTimerMaxMs) timer_ms = kSleepTimerMaxMs;

  if (!display_acquire(kDisplayLockMs)) {
    ESP_LOGW(kTag, "light sleep skipped: the panel is still busy after %d ms", kDisplayLockMs);
    return -1;
  }
  // 先讀一次 TCA9555 的輸入把它的 INT 放開（讀輸入暫存器 INT 就釋放；一定要在拿 I2C 閘門之前：讀它本身要走閘門）；讀失敗不擋睡眠
  uint16_t dummy_in = 0;
  tca_read_fresh(&dummy_in);
  if (!i2c_quiesce(kI2cQuiesceMs)) {
    display_release();
    ESP_LOGW(kTag, "light sleep skipped: an I2C transfer is still running after %d ms", kI2cQuiesceMs);
    return -1;
  }

  uint32_t enable = 0, stuck = 0;
  const int hold = ml_ls_plan(wake_mask, levels_low(wake_mask), &enable, &stuck);
  if (hold != 0) {
    *woke_by = levels_low(wake_mask) & (ML_WAKE_POWER | ML_WAKE_SIDE);
    i2c_resume();
    display_release();
    return panel_wait ? -1 : 0;   // 電源鍵或側鍵正按著：那是一個還沒處理完的輸入，不睡
  }
  if (panel_wait && (enable & ML_WAKE_BUSY) == 0) {   // BUSY is already low (the refresh finished while we got ready): nothing to wait for
    i2c_resume();
    display_release();
    return -1;
  }
  if (stuck != 0 && !panel_wait) {
    ESP_LOGW(kTag, "light sleep: wake source(s) 0x%x already low (INT stuck?); left out of this sleep", static_cast<unsigned>(stuck));
  }

  charger_suspend_for_sleep();
  touch_before_sleep();
  esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
  for (uint32_t bit : kWakeBits) {
    const gpio_num_t g = static_cast<gpio_num_t>(wake_gpio_of(bit));
    if ((enable & bit) != 0) {
      if (gpio_wakeup_enable(g, GPIO_INTR_LOW_LEVEL) != ESP_OK) {
        ESP_LOGW(kTag, "wake source GPIO%d config failed", static_cast<int>(g));
      }
    } else {
      gpio_wakeup_disable(g);
    }
  }
  esp_sleep_enable_gpio_wakeup();
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(timer_ms) * 1000ULL);

  // 面板的 RST 在睡眠期間 SPI 週邊掉電時容易漂：鎖在高電位，避免誤重置讓墨水漂移（原廠 EpdRstHoldForLightSleep）
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_EPD_RST), 1);
  const esp_err_t hold_err = gpio_hold_en(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  if (hold_err != ESP_OK) {
    ESP_LOGW(kTag, "gpio_hold_en(EPD_RST): %s", esp_err_to_name(hold_err));
  }
  if (!panel_wait) {
    ESP_LOGI(kTag, "light sleep enter timer=%ums wake=0x%x", static_cast<unsigned>(timer_ms), static_cast<unsigned>(enable));
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(kUartDrainMs));   // log 送出去（USB-Serial/JTAG 沒有 uart_wait_tx_idle 可用；有 USB 時政策本來就不睡）
  }

  const int64_t t0 = esp_timer_get_time();
  const esp_err_t err = esp_light_sleep_start();
  const int64_t slept_ms = (esp_timer_get_time() - t0) / 1000;
  if (slept_ms_out != nullptr && err == ESP_OK && slept_ms > 0) {
    *slept_ms_out = static_cast<uint32_t>(slept_ms);
  }

  // 醒來：先把還在的狀態讀下來（原廠：醒瞬間先鎖存電源鍵電位，再打 log）。S3 沒有「是哪個 GPIO 叫醒的」的狀態暫存器
  // （esp_sleep_get_gpio_wakeup_status 只有別的晶片有），所以用醒來當下哪些腳還是低電位來推；短按在讀之前就放開了的算 ML_WAKE_UNKNOWN。
  const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  uint32_t by = 0;
  if (cause == ESP_SLEEP_WAKEUP_GPIO) {
    by = levels_low(enable);
    if (by == 0) {
      by = ML_WAKE_UNKNOWN;
    }
  }
  // The panel's BUSY line going low is the panel telling us it is done, not a person: only a touch or a key counts as a person.
  const bool person = cause == ESP_SLEEP_WAKEUP_GPIO && !(panel_wait && (by & ML_WAKE_BUSY) != 0 && (by & ~static_cast<uint32_t>(ML_WAKE_BUSY)) == 0);
  gpio_hold_dis(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_EPD_RST), 1);
  for (uint32_t bit : kWakeBits) {
    gpio_wakeup_disable(static_cast<gpio_num_t>(wake_gpio_of(bit)));
  }
  charger_resume_after_sleep();
  i2c_resume();
  if (person) {
    input_after_wake();   // 人叫醒的：觸控 task 立刻開始追蹤（叫醒的接觸不吃，它是待機頁滑桿的第一批點）、吃掉還按著的鍵、記成輸入活動
  } else {
    touch_after_wake(false);   // 計時器（或面板）叫醒：不是使用者在動，只把觸控中斷恢復成下降沿
  }
  display_release();
  *woke_by = by & ~static_cast<uint32_t>(ML_WAKE_BUSY);
  if (!panel_wait) {
    ESP_LOGI(kTag, "light sleep exit: %s cause=%d by=0x%x slept_ms=%lld", esp_err_to_name(err), static_cast<int>(cause), static_cast<unsigned>(by), static_cast<long long>(slept_ms));
  }
  return err == ESP_OK ? 0 : -1;
}

}  // namespace

int light_sleep(uint32_t wake_mask, uint32_t timer_ms, uint32_t *woke_by, uint32_t *slept_ms_out) {
  return sleep_core(wake_mask & ~static_cast<uint32_t>(ML_WAKE_BUSY), timer_ms, woke_by, slept_ms_out, false);
}

int busy_sleep(uint32_t max_ms) {
  uint32_t by = 0;
  return sleep_core(ML_WAKE_POWER | ML_WAKE_TOUCH | ML_WAKE_BUSY, max_ms, &by, nullptr, true);
}

int deep_sleep(uint32_t wake_mask) {
  wake_mask &= ML_WAKE_POWER | ML_WAKE_TOUCH;
  if (!display_acquire(kDisplayLockMs)) {
    ESP_LOGW(kTag, "deep sleep skipped: the panel is still busy after %d ms", kDisplayLockMs);
    return -1;
  }
  uint16_t dummy_in = 0;
  tca_read_fresh(&dummy_in);   // 先讀一次輸入把 TCA9555 的 INT 放開（要在拿 I2C 閘門之前）
  if (!i2c_quiesce(kI2cQuiesceMs)) {
    display_release();
    ESP_LOGW(kTag, "deep sleep skipped: an I2C transfer is still running after %d ms", kI2cQuiesceMs);
    return -1;
  }
  uint32_t enable = 0, stuck = 0;
  const int hold = ml_ls_plan(wake_mask, levels_low(wake_mask), &enable, &stuck);
  if (hold != 0 || (enable & ML_WAKE_POWER) == 0) {
    i2c_resume();
    display_release();
    ESP_LOGW(kTag, "deep sleep skipped: the power key is held or cannot be a wake source (enable=0x%x)", static_cast<unsigned>(enable));
    return -1;   // 電源鍵是一定要有的喚醒源：沒有它就只剩斷電重來才醒得了
  }
  if (stuck != 0) {
    ESP_LOGW(kTag, "deep sleep: wake source(s) 0x%x already low (touch INT stuck?); left out of this sleep", static_cast<unsigned>(stuck));
  }
  touch_before_sleep();
  uint64_t ext1 = 0;
  for (uint32_t bit : kWakeBits) {
    if ((enable & bit) != 0) {
      const gpio_num_t g = static_cast<gpio_num_t>(wake_gpio_of(bit));
      rtc_gpio_pullup_en(g);   // 兩個喚醒腳閒置時是高電位：RTC_PERIPH 保持供電，內部上拉才有用（下面）
      rtc_gpio_pulldown_dis(g);
      ext1 |= 1ULL << static_cast<int>(g);
    }
  }
  esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
  esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON);
  const esp_err_t werr = esp_sleep_enable_ext1_wakeup_io(ext1, ESP_EXT1_WAKEUP_ANY_LOW);
  if (werr != ESP_OK) {
    ESP_LOGW(kTag, "deep sleep skipped: ext1 wake config failed: %s", esp_err_to_name(werr));
    touch_after_wake(false);
    i2c_resume();
    display_release();
    return -1;
  }
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_EPD_RST), 1);   // 面板的 RST 在深睡時鎖在高電位，避免誤重置讓墨水漂移（原廠 EpdRstHoldForLightSleep 同一個做法）
  gpio_hold_en(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  gpio_deep_sleep_hold_en();
  ESP_LOGI(kTag, "deep sleep enter wake=0x%x (ext1 any low, pins 0x%llx)", static_cast<unsigned>(enable), static_cast<unsigned long long>(ext1));
  fflush(stdout);
  vTaskDelay(pdMS_TO_TICKS(kUartDrainMs));
  esp_deep_sleep_start();   // 不返回；醒來是重開機（power_init 放開 EPD_RST 的鎖）
  // 萬一被拒絕：恢復，讓呼叫者過一陣子再試（面板鎖與 I2C 閘門都還拿著，這裡放掉）
  gpio_hold_dis(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  gpio_deep_sleep_hold_dis();
  touch_after_wake(false);
  i2c_resume();
  display_release();
  return -1;
}

void power_off_prepare() {
  if (g_off_prepared) {
    return;
  }
  g_off_prepared = true;
  // 原廠 BeginPowerOffLocked：「关机第一件事：触摸深睡」
  touch_enter_sleep();
  // 原廠 PrepareForPowerOff：PA 關；MAIN_PWR、SCREEN_SOCKET_PWR 保持高（關機畫面刷新時外設軌要在）
  tca_set(ML_EXP_PA, false);
  tca_set(ML_EXP_MAIN_PWR, true);
  tca_set(ML_EXP_SCREEN_SOCKET_PWR, true);
  ESP_LOGW(kTag, "power-off prep: touch asleep, PA off, MAIN/SCREEN rails held");
}

[[noreturn]] void power_off_now() {
  power_off_prepare();
  ESP_LOGW(kTag, "PWR_KEY_PULSE");
  const int64_t t0 = esp_timer_get_time();
  while ((esp_timer_get_time() - t0) / 1000 < kPulseGiveUpMs) {
    tca_set(ML_EXP_PWR_KEY_PULSE, true);
    vTaskDelay(pdMS_TO_TICKS(kPulseHalfMs));
    tca_set(ML_EXP_PWR_KEY_PULSE, false);
    vTaskDelay(pdMS_TO_TICKS(kPulseHalfMs));
  }
  // 10 秒了還活著：USB 供電，脈衝切不掉。脈衝停在空閒高，改進深睡等電源鍵（醒來＝重開機）。
  tca_set(ML_EXP_PWR_KEY_PULSE, true);
  ESP_LOGW(kTag, "still powered after %lld s of PWR_KEY pulses (USB-powered): deep sleep, the POWER key wakes it", static_cast<long long>(kPulseGiveUpMs / 1000));
  fflush(stdout);
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_EPD_RST), 1);
  gpio_hold_en(static_cast<gpio_num_t>(ML_PIN_EPD_RST));
  gpio_deep_sleep_hold_en();
  rtc_gpio_pullup_en(static_cast<gpio_num_t>(ML_PIN_POWER));
  rtc_gpio_pulldown_dis(static_cast<gpio_num_t>(ML_PIN_POWER));
  esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
  esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON);
  esp_sleep_enable_ext1_wakeup_io(1ULL << ML_PIN_POWER, ESP_EXT1_WAKEUP_ANY_LOW);
  for (;;) {
    esp_deep_sleep_start();   // 不返回；萬一返回（被拒絕）就再試，不能讓機器回到正常執行
    vTaskDelay(pdMS_TO_TICKS(1000));
  }
}

void vibe_pulse(int ms) {
  if (g_vibe_timer == nullptr) {
    return;
  }
  const int d = ms > 0 ? ms : kVibeDefaultMs;
  esp_timer_stop(g_vibe_timer);
  gpio_set_direction(static_cast<gpio_num_t>(ML_PIN_VIBE), GPIO_MODE_OUTPUT);  // 原廠：浅睡後可能丟輸出態，每次脈衝前再釘一次
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_VIBE), 1);
  if (esp_timer_start_once(g_vibe_timer, static_cast<uint64_t>(d) * 1000ULL) != ESP_OK) {
    gpio_set_level(static_cast<gpio_num_t>(ML_PIN_VIBE), 0);
  }
}

}  // namespace board
