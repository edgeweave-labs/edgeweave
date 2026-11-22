// SHT40（I2C0：GPIO19／20，位址 0x44）與電池電壓（GPIO1 的 ADC，量測前拉高 GPIO21）。
#pragma once

#include <cstdint>

namespace board {

bool sensors_init();

struct Climate {
  float temperature_c = 0.0f;
  float humidity_pct = 0.0f;
  bool ok = false;
};
Climate sht40_read();

// 電池毫伏（分壓 ×2）；讀不到回 0。每次呼叫自己拉高 VBAT_EN、等 10 ms、量完拉低。
uint32_t battery_millivolts();
uint8_t battery_percent(uint32_t millivolts);

}  // namespace board
