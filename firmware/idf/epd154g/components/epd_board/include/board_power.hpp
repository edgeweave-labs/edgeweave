// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/include/board_power.hpp).
// Local changes: none (verbatim).
// Power rails. Nothing else on this board works until these are switched on.
//
// The three enables do NOT share a polarity — confirmed against the vendor's
// board_power_bsp.cpp:
//   EPD   (GPIO6)  active-LOW   (0 = on)
//   Audio (GPIO42) active-LOW   (0 = on)
//   VBAT  (GPIO17) active-HIGH  (1 = on)
// Assuming a uniform polarity here leaves the panel dark with otherwise
// perfectly correct SPI traffic.
#pragma once

namespace board {

void power_init();

// Deep sleep isolates every GPIO by default, which releases the VBAT latch on
// GPIO17 and switches the whole board off — it then never wakes, because there
// is nothing left powered to run the wake timer. Latch the pin's level through
// sleep before calling esp_deep_sleep_start(), and release the latch on the
// next boot so the pin can be driven normally again.
void power_hold_through_sleep();
void power_release_hold();
void power_epd_on();
void power_epd_off();
void power_vbat_on();
void power_audio_on();
void power_audio_off();

}  // namespace board
