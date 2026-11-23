// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// 上電順序與電源相關的周邊。順序照原廠建構子 MetalioEInk4Board()（metalio_e_ink_4_board.cc）：
//   I2C 匯流排 → TCA9555（電源腳、PA 關、USB 路徑、觸控重置）→ 震動馬達 → BQ27220 → （SC7A20H、PCF8563：這一波不用）→ CX25601N → （藍牙音訊 UART：不用）→ SD 卡 DAT3。
// 其後 app_main 接著 display_init（SSD1677）→ touch_init（CST816S）→ keys_init，和原廠順序一致。
// 一定要在最前面：TCA9555 P0.0（USB_MUX_SEL）拉高，否則下次燒不了錄；它在 tca_begin 的第一個寫入（輸出鎖存）裡就是高。
#include "board_power.hpp"

#include "board_i2c.hpp"
#include "charger.hpp"
#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_pins.h"
#include "sdkconfig.h"
#include "tca9555.hpp"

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
  if (i2c_master_probe(bus, ML_I2C_ADDR_BQ27220, kGaugeProbeMs) != ESP_OK) {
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

// 讀一個 16 位元暫存器。逾時（ESP_ERR_TIMEOUT）重試一次再算失敗（SOURCE.md 偏差 21）：真機看到 OTA 寫 flash 的那一刻讀取逾時一次、下一次就好
// （flash 操作期間 cache 關閉，I2C 的等待來不及醒來）。重試成功不記錄、不累計匯流排恢復計數；其他錯誤（NACK 等）不重試。
// 整次讀取最多 (1＋ML_I2C_RETRY_MAX)×kGaugeTimeoutMs＝100 ms，而且在 g_gauge_lock 之內，不會無限等。
bool gauge_read_u16(uint8_t reg, uint16_t *out) {
  if (g_gauge_lock != nullptr) {
    xSemaphoreTake(g_gauge_lock, portMAX_DELAY);
  }
  bool ok = false;
  if (g_gauge != nullptr || ((esp_timer_get_time() - g_gauge_try_us) >= kGaugeRetryUs && gauge_begin())) {
    uint8_t buf[2] = {0, 0};
    esp_err_t e = ESP_FAIL;
    for (unsigned attempt = 1;; ++attempt) {
      e = i2c_master_transmit_receive(g_gauge, &reg, 1, buf, sizeof(buf), kGaugeTimeoutMs);
      if (e == ESP_OK || !ml_i2c_should_retry(e == ESP_ERR_TIMEOUT, attempt)) {
        break;
      }
    }
    i2c_note(e);  // 只把最後的結果報給匯流排恢復計數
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
bool charger_present() { return charger_ready(); }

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
