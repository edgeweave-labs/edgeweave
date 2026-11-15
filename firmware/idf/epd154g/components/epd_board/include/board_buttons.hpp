// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/include/board_buttons.hpp).
// Local changes: removed the gesture/press-count/wait_for_boot_tap declarations.
// BOOT (GPIO0) and PWR (GPIO18) are the only two buttons on this board.
//
// GPIO0 stays input + pull-up and is never driven: holding BOOT while powering
// on must keep working as the ROM download-mode escape hatch. That is also why
// engineering mode is entered from a post-boot window rather than a
// hold-at-power-on gesture, which the ROM bootloader would claim first.
#pragma once

namespace board {

void buttons_init();

// Holds GPIO0 high through deep sleep so ext1 wakes on a real press rather
// than on a floating pin. Call immediately before esp_deep_sleep_start().
void buttons_arm_wake();
bool boot_pressed();

bool pwr_pressed();

}  // namespace board
