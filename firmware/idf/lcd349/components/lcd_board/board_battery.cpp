// 電池：ADC1_CH3（GPIO4），3:1 分壓。百分比曲線還沒量過，只報毫伏數。
#include "board_battery.hpp"

#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char *kTag = "battery";
constexpr adc_channel_t kChannel = ADC_CHANNEL_3;
constexpr int kDividerRatio = 3;

adc_oneshot_unit_handle_t g_unit = nullptr;
adc_cali_handle_t g_cali = nullptr;
bool g_calibrated = false;

}  // namespace

bool battery_init() {
  adc_oneshot_unit_init_cfg_t unit_config = {};
  unit_config.unit_id = ADC_UNIT_1;
  if (adc_oneshot_new_unit(&unit_config, &g_unit) != ESP_OK) {
    return false;
  }
  adc_oneshot_chan_cfg_t channel_config = {};
  channel_config.atten = ADC_ATTEN_DB_12;
  channel_config.bitwidth = ADC_BITWIDTH_DEFAULT;
  if (adc_oneshot_config_channel(g_unit, kChannel, &channel_config) != ESP_OK) {
    return false;
  }
  adc_cali_curve_fitting_config_t cali_config = {};
  cali_config.unit_id = ADC_UNIT_1;
  cali_config.chan = kChannel;
  cali_config.atten = ADC_ATTEN_DB_12;
  cali_config.bitwidth = ADC_BITWIDTH_DEFAULT;
  g_calibrated = adc_cali_create_scheme_curve_fitting(&cali_config, &g_cali) == ESP_OK;
  if (!g_calibrated) {
    ESP_LOGW(kTag, "no eFuse calibration; voltage is approximate");
  }
  return true;
}

uint32_t battery_millivolts() {
  if (g_unit == nullptr) {
    return 0;
  }
  int raw = 0;
  if (adc_oneshot_read(g_unit, kChannel, &raw) != ESP_OK) {
    return 0;
  }
  int millivolts = 0;
  if (g_calibrated) {
    if (adc_cali_raw_to_voltage(g_cali, raw, &millivolts) != ESP_OK) {
      return 0;
    }
  } else {
    millivolts = raw * 3100 / 4095;
  }
  return static_cast<uint32_t>(millivolts * kDividerRatio);
}

}  // namespace board
