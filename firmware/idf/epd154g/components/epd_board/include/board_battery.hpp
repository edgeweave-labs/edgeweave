// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/include/board_battery.hpp).
// Local changes: none (verbatim).
// Battery sense: GPIO4 / ADC1 channel 3, behind a 200K/200K divider.
#pragma once

#include <cstdint>

namespace board {

bool battery_init();
uint32_t battery_millivolts();
uint8_t battery_percent(uint32_t millivolts);

}  // namespace board
