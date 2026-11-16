// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/board_battery.cpp).
// Local changes: none (verbatim).
#include "board_battery.hpp"

#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char* kTag = "battery";
// GPIO4 = ADC1 channel 3, behind a 200K/200K divider, so VBAT = VADC * 2.
constexpr adc_channel_t kChannel = ADC_CHANNEL_3;
constexpr int kDividerRatio = 2;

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
  channel_config.atten = ADC_ATTEN_DB_12;  // full-scale ~3.1V at the pin
  channel_config.bitwidth = ADC_BITWIDTH_DEFAULT;
  if (adc_oneshot_config_channel(g_unit, kChannel, &channel_config) != ESP_OK) {
    return false;
  }

  adc_cali_curve_fitting_config_t cali_config = {};
  cali_config.unit_id = ADC_UNIT_1;
  cali_config.chan = kChannel;
  cali_config.atten = ADC_ATTEN_DB_12;
  cali_config.bitwidth = ADC_BITWIDTH_DEFAULT;
  g_calibrated =
      adc_cali_create_scheme_curve_fitting(&cali_config, &g_cali) == ESP_OK;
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
    // Coarse fallback: 12-bit full scale mapped to ~3100 mV.
    millivolts = raw * 3100 / 4095;
  }
  return static_cast<uint32_t>(millivolts * kDividerRatio);
}

uint8_t battery_percent(uint32_t millivolts) {
  // Straight-line approximation across a single Li-ion cell's usable band.
  // Deliberately crude: this drives a coarse warning threshold and a glanceable
  // readout, not a fuel gauge, and a real discharge curve would need
  // per-cell characterisation this project has not done.
  //
  // kFullMv 校準紀錄（2026-11-16，真機）：長期插電的兩次醒來讀到 4078／4086 mV
  // 且不再往上爬——這顆板子的充電路徑最高就到 ~4.08V（不是 4.2V），所以滿電
  // 定在 4070：充滿顯示 100%，不再卡在 86%。沒有三用電表，有表的人請重驗。
  constexpr uint32_t kEmptyMv = 3300;
  constexpr uint32_t kFullMv = 4070;
  if (millivolts <= kEmptyMv) {
    return 0;
  }
  if (millivolts >= kFullMv) {
    return 100;
  }
  return static_cast<uint8_t>((millivolts - kEmptyMv) * 100 /
                              (kFullMv - kEmptyMv));
}

}  // namespace board
