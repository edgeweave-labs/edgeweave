#include "board_sensors.hpp"

#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "e1002_logic.h"
#include "e1002_pins.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

const char *kTag = "e1002";

constexpr uint8_t kSht40MeasureHighPrecision = 0xFD;  // SHT4x 資料手冊：高精度量測，最長約 8.3 ms
constexpr adc_channel_t kVbatChannel = ADC_CHANNEL_0;  // GPIO1 ＝ ADC1 通道 0（原理圖 VBAT_ADC）

i2c_master_bus_handle_t g_bus = nullptr;
i2c_master_dev_handle_t g_sht40 = nullptr;
adc_oneshot_unit_handle_t g_adc = nullptr;
adc_cali_handle_t g_cali = nullptr;

}  // namespace

bool sensors_init() {
  i2c_master_bus_config_t bus = {};
  bus.clk_source = I2C_CLK_SRC_DEFAULT;
  bus.i2c_port = I2C_NUM_0;
  bus.sda_io_num = static_cast<gpio_num_t>(E1002_PIN_I2C0_SDA);
  bus.scl_io_num = static_cast<gpio_num_t>(E1002_PIN_I2C0_SCL);
  bus.glitch_ignore_cnt = 7;
  bus.flags.enable_internal_pullup = true;  // 板上 SHT40 那邊另有 4.7K 上拉（原理圖第 6 頁）
  if (i2c_new_master_bus(&bus, &g_bus) != ESP_OK) {
    ESP_LOGE(kTag, "i2c0 bus init failed");
    return false;
  }
  i2c_device_config_t dev = {};
  dev.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  dev.device_address = E1002_SHT40_ADDR;
  dev.scl_speed_hz = 100000;
  if (i2c_master_bus_add_device(g_bus, &dev, &g_sht40) != ESP_OK) {
    ESP_LOGE(kTag, "sht40 add failed");
    return false;
  }

  gpio_config_t en = {};
  en.mode = GPIO_MODE_OUTPUT;
  en.pin_bit_mask = 1ULL << E1002_PIN_VBAT_EN;
  gpio_config(&en);
  gpio_set_level(static_cast<gpio_num_t>(E1002_PIN_VBAT_EN), 0);

  adc_oneshot_unit_init_cfg_t unit = {};
  unit.unit_id = ADC_UNIT_1;
  if (adc_oneshot_new_unit(&unit, &g_adc) != ESP_OK) {
    return false;
  }
  adc_oneshot_chan_cfg_t ch = {};
  ch.atten = ADC_ATTEN_DB_12;  // Zephyr dts：ADC_GAIN_1_4（約 3.1 V 滿刻度）；電池 4.2 V 經 ÷2 約 2.1 V
  ch.bitwidth = ADC_BITWIDTH_DEFAULT;
  if (adc_oneshot_config_channel(g_adc, kVbatChannel, &ch) != ESP_OK) {
    return false;
  }
  adc_cali_curve_fitting_config_t cali = {};
  cali.unit_id = ADC_UNIT_1;
  cali.chan = kVbatChannel;
  cali.atten = ADC_ATTEN_DB_12;
  cali.bitwidth = ADC_BITWIDTH_DEFAULT;
  if (adc_cali_create_scheme_curve_fitting(&cali, &g_cali) != ESP_OK) {
    ESP_LOGW(kTag, "no eFuse calibration for the ADC; battery voltage is approximate");
    g_cali = nullptr;
  }
  return true;
}

Climate sht40_read() {
  Climate c;
  if (g_sht40 == nullptr) {
    return c;
  }
  if (i2c_master_transmit(g_sht40, &kSht40MeasureHighPrecision, 1, pdMS_TO_TICKS(100)) != ESP_OK) {
    return c;
  }
  vTaskDelay(pdMS_TO_TICKS(12));
  uint8_t raw[6] = {};
  if (i2c_master_receive(g_sht40, raw, sizeof(raw), pdMS_TO_TICKS(100)) != ESP_OK) {
    return c;
  }
  if (e1002_sht40_convert(raw, &c.temperature_c, &c.humidity_pct) != 0) {
    ESP_LOGW(kTag, "sht40 crc mismatch");
    return c;
  }
  c.ok = true;
  return c;
}

uint32_t battery_millivolts() {
  if (g_adc == nullptr) {
    return 0;
  }
  gpio_set_level(static_cast<gpio_num_t>(E1002_PIN_VBAT_EN), 1);
  vTaskDelay(pdMS_TO_TICKS(10));  // Zephyr dts：power-on-sample-delay-us = 10000
  int sum = 0, ok = 0;
  for (int i = 0; i < 4; ++i) {
    int raw = 0;
    if (adc_oneshot_read(g_adc, kVbatChannel, &raw) == ESP_OK) {
      int mv = 0;
      if (g_cali != nullptr) {
        if (adc_cali_raw_to_voltage(g_cali, raw, &mv) != ESP_OK) {
          continue;
        }
      } else {
        mv = raw * 3100 / 4095;
      }
      sum += mv;
      ++ok;
    }
  }
  gpio_set_level(static_cast<gpio_num_t>(E1002_PIN_VBAT_EN), 0);
  return ok == 0 ? 0 : e1002_vbat_mv(static_cast<uint32_t>(sum / ok));
}

uint8_t battery_percent(uint32_t millivolts) { return e1002_battery_percent(millivolts); }

}  // namespace board
