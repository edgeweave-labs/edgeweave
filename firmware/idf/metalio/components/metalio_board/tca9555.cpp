// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
#include "tca9555.hpp"

#include "board_i2c.hpp"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "tca9555";

constexpr uint8_t kRegInput = 0x00;      // 輸入 Port0／Port1
constexpr uint8_t kRegOutput = 0x02;     // 輸出 Port0／Port1
constexpr uint8_t kRegDirection = 0x06;  // 方向：1＝輸入
constexpr uint32_t kSpeedHz = 400000;    // 原廠元件的 I2C_CLK_SPEED
constexpr int kTimeoutMs = 100;          // 原廠元件用 1000 ms；這裡 100 ms（原廠自己的 probe 也是 100 ms），見 SOURCE.md
constexpr int kProbeTimeoutMs = 100;     // 原廠 kProbeTimeoutMs
constexpr int kAttempts = 10;            // 原廠 kAttempts
constexpr int kCacheMs = 20;             // 原廠 kInputCacheTtlTicks（20 ms）
constexpr int kBackoffMs = 200;          // 原廠 kInputFailBackoffTicks（200 ms）

i2c_master_dev_handle_t g_dev = nullptr;
bool g_ready = false;
uint16_t g_out = 0xFFFF;
uint16_t g_dir = 0xFFFF;
SemaphoreHandle_t g_lock = nullptr;

uint32_t g_cache_value = 0xFFFF;  // 預設高＝未按下（低有效）
int64_t g_cache_us = 0;
int64_t g_fail_until_us = 0;
int64_t g_fail_log_us = 0;
bool g_cache_valid = false;

bool write_reg16(uint8_t reg, uint16_t v) {
  const uint8_t data[3] = {reg, static_cast<uint8_t>(v & 0xFF), static_cast<uint8_t>(v >> 8)};
  return i2c_note(i2c_tx(g_dev, data, sizeof(data), kTimeoutMs)) == ESP_OK;
}

}  // namespace

bool tca_begin(i2c_master_bus_handle_t bus, uint16_t out_init, uint16_t dir_init) {
  if (bus == nullptr) {
    return false;
  }
  if (g_ready) {
    return true;
  }
  if (g_lock == nullptr) {
    g_lock = xSemaphoreCreateMutex();
  }
  // 原廠 beginImpl：上電偶發匯流排未穩／SDA 粘滯，所以先等 20 ms；失敗就等 30×i ms、重設匯流排再試，最多 10 次。
  vTaskDelay(pdMS_TO_TICKS(20));
  esp_err_t ret = ESP_FAIL;
  for (int i = 0; i < kAttempts; ++i) {
    if (i > 0) {
      ESP_LOGW(kTag, "init retry %d/%d after %s", i + 1, kAttempts, esp_err_to_name(ret));
      vTaskDelay(pdMS_TO_TICKS(30 * i));
      i2c_master_bus_reset(bus);
    }
    ret = i2c_master_probe(bus, ML_I2C_ADDR_TCA9555, kProbeTimeoutMs);
    if (ret != ESP_OK) {
      continue;
    }
    i2c_device_config_t cfg = {};
    cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
    cfg.device_address = ML_I2C_ADDR_TCA9555;
    cfg.scl_speed_hz = kSpeedHz;
    ret = i2c_master_bus_add_device(bus, &cfg, &g_dev);
    if (ret != ESP_OK) {
      g_dev = nullptr;
      continue;
    }
    // 第一個寫入是輸出鎖存（含 USB_MUX_SEL＝高），再寫方向。原廠元件是先寫方向 0xFFFF、再寫輸出 0xFFFF、再逐組改方向，見 SOURCE.md。
    g_out = out_init;
    g_dir = dir_init;
    if (write_reg16(kRegOutput, g_out) && write_reg16(kRegDirection, g_dir)) {
      g_ready = true;
      ESP_LOGI(kTag, "TCA9555 ready addr=0x%02x out=0x%04x in=0x%04x", ML_I2C_ADDR_TCA9555, static_cast<unsigned>(ML_EXP_OUT_MASK),
               static_cast<unsigned>(ML_EXP_IN_MASK));
      return true;
    }
    ret = ESP_FAIL;
    i2c_master_bus_rm_device(g_dev);
    g_dev = nullptr;
  }
  ESP_LOGE(kTag, "TCA9555 unavailable (%s); continuing without the IO expander", esp_err_to_name(ret));
  return false;
}

bool tca_ready() { return g_ready; }

bool tca_set(uint16_t mask, bool high) {
  if (!g_ready) {
    return false;
  }
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const uint16_t next = high ? static_cast<uint16_t>(g_out | mask) : static_cast<uint16_t>(g_out & ~mask);
  const bool ok = write_reg16(kRegOutput, next);
  if (ok) {
    g_out = next;
  }
  xSemaphoreGive(g_lock);
  if (!ok) {
    ESP_LOGW(kTag, "write output 0x%04x failed", static_cast<unsigned>(next));
  }
  return ok;
}

bool tca_read(uint16_t *inputs) {
  if (!g_ready || inputs == nullptr) {
    return false;
  }
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const int64_t now = esp_timer_get_time();
  bool ok = true;
  if (g_cache_valid && (now - g_cache_us) / 1000 < kCacheMs) {
    // 快取還新鮮
  } else if (g_fail_until_us != 0 && now < g_fail_until_us) {
    // 失敗冷卻中：沿用上次成功的值，不再打 I2C
  } else {
    const uint8_t reg = kRegInput;
    uint8_t raw[2] = {0, 0};
    if (i2c_note(i2c_txrx(g_dev, &reg, 1, raw, sizeof(raw), kTimeoutMs)) == ESP_OK) {
      g_cache_value = static_cast<uint32_t>(raw[1]) << 8 | raw[0];
      g_cache_us = now;
      g_cache_valid = true;
      g_fail_until_us = 0;
    } else {
      g_fail_until_us = now + kBackoffMs * 1000LL;
      if (g_fail_log_us == 0 || (now - g_fail_log_us) / 1000 >= 5000) {
        g_fail_log_us = now;
        ESP_LOGW(kTag, "input read failed%s", g_cache_valid ? ", using the cached value" : "");
      }
      ok = g_cache_valid;
    }
  }
  *inputs = static_cast<uint16_t>(g_cache_value);
  xSemaphoreGive(g_lock);
  return ok;
}

bool tca_read_fresh(uint16_t *inputs) {
  if (!g_ready || inputs == nullptr) {
    return false;
  }
  xSemaphoreTake(g_lock, portMAX_DELAY);
  g_cache_valid = false;   // 不用快取、也不管失敗冷卻：要真的讀一次硬體（讀輸入暫存器會讓 TCA9555 的 INT 放開）
  g_fail_until_us = 0;
  xSemaphoreGive(g_lock);
  return tca_read(inputs);
}

bool tca_rewrite() {
  if (!g_ready) {
    return false;
  }
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const bool ok = write_reg16(kRegOutput, g_out) && write_reg16(kRegDirection, g_dir);
  xSemaphoreGive(g_lock);
  return ok;
}

}  // namespace board
