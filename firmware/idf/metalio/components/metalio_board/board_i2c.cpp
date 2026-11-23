// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
#include "board_i2c.hpp"

#include "driver/gpio.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "i2c";
constexpr unsigned kI2cRecoverAfter = 5;
constexpr int64_t kI2cRecoverGapMs = 500;

i2c_master_bus_handle_t g_bus = nullptr;
unsigned g_fail = 0;
unsigned g_recoveries = 0;
int64_t g_last_recover_us = -1000000;

// 原廠 MetalioI2cBus_RecoverPins：SDA 被從設備拉住時，用 SCL 打最多 9 個時脈把它放開，再送 STOP
void recover_pins() {
  gpio_config_t conf = {};
  conf.pin_bit_mask = (1ULL << ML_PIN_I2C_SDA) | (1ULL << ML_PIN_I2C_SCL);
  conf.mode = GPIO_MODE_INPUT_OUTPUT_OD;
  conf.pull_up_en = GPIO_PULLUP_ENABLE;
  conf.pull_down_en = GPIO_PULLDOWN_DISABLE;
  conf.intr_type = GPIO_INTR_DISABLE;
  gpio_config(&conf);
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SDA), 1);
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SCL), 1);
  esp_rom_delay_us(10);
  for (int i = 0; i < 9 && gpio_get_level(static_cast<gpio_num_t>(ML_PIN_I2C_SDA)) == 0; ++i) {
    gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SCL), 0);
    esp_rom_delay_us(5);
    gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SCL), 1);
    esp_rom_delay_us(5);
  }
  // STOP
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SDA), 0);
  esp_rom_delay_us(5);
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SCL), 1);
  esp_rom_delay_us(5);
  gpio_set_level(static_cast<gpio_num_t>(ML_PIN_I2C_SDA), 1);
  esp_rom_delay_us(5);
}

}  // namespace

bool i2c_open() {
  if (g_bus != nullptr) {
    i2c_del_master_bus(g_bus);
    g_bus = nullptr;
  }
  recover_pins();
  i2c_master_bus_config_t cfg = {};
  cfg.i2c_port = I2C_NUM_0;
  cfg.sda_io_num = static_cast<gpio_num_t>(ML_PIN_I2C_SDA);
  cfg.scl_io_num = static_cast<gpio_num_t>(ML_PIN_I2C_SCL);
  cfg.clk_source = I2C_CLK_SRC_DEFAULT;
  cfg.glitch_ignore_cnt = 7;
  cfg.intr_priority = 0;
  cfg.trans_queue_depth = 0;
  cfg.flags.enable_internal_pullup = 1;
  const esp_err_t e = i2c_new_master_bus(&cfg, &g_bus);
  if (e != ESP_OK) {
    ESP_LOGE(kTag, "i2c_new_master_bus: %s", esp_err_to_name(e));
    g_bus = nullptr;
    return false;
  }
  g_fail = 0;
  return true;
}

i2c_master_bus_handle_t i2c_bus() { return g_bus; }

esp_err_t i2c_note(esp_err_t err) {
  if (err == ESP_OK) {
    g_fail = 0;
    return err;
  }
  if (++g_fail >= kI2cRecoverAfter && g_bus != nullptr) {
    const int64_t now = esp_timer_get_time();
    if ((now - g_last_recover_us) / 1000 >= kI2cRecoverGapMs) {
      g_last_recover_us = now;
      ++g_recoveries;
      ESP_LOGW(kTag, "%u consecutive I2C failures (last %s): resetting the bus (recovery #%u)", g_fail, esp_err_to_name(err), g_recoveries);
      i2c_master_bus_reset(g_bus);
      g_fail = 0;
    }
  }
  return err;
}

unsigned i2c_recoveries() { return g_recoveries; }

}  // namespace board
