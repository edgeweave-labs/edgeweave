// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/board_display.cpp).
// Local changes: none (verbatim).
#include "board_display.hpp"

#include "board_power.hpp"
#include "epaper_port.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {

void display_begin(Waveform waveform) {
  power_vbat_on();
  power_epd_on();
  // The rail needs a moment to settle before the driver asserts RST.
  vTaskDelay(pdMS_TO_TICKS(50));

  if (waveform == Waveform::Fast) {
    epaper_port_init_fast();
  } else {
    epaper_port_init();
  }
}

void display_begin_tuned(uint8_t forced_temperature) {
  power_vbat_on();
  power_epd_on();
  vTaskDelay(pdMS_TO_TICKS(50));
  epaper_port_init_fast_tuned(forced_temperature);
}

void display_push(const uint8_t* framebuffer) {
  epaper_port_display(framebuffer);
}

void display_end() {
  epaper_port_sleep();
  power_epd_off();
}

}  // namespace board
