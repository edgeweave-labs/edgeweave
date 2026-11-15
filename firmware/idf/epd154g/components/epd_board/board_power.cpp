// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/board_power.cpp).
// Local changes: none (verbatim).
#include "board_power.hpp"

#include "driver/gpio.h"

namespace board {
namespace {

constexpr gpio_num_t kEpdPower = GPIO_NUM_6;
constexpr gpio_num_t kAudioPower = GPIO_NUM_42;
constexpr gpio_num_t kVbatPower = GPIO_NUM_17;

}  // namespace

void power_init() {
  gpio_config_t config = {};
  config.mode = GPIO_MODE_OUTPUT;
  config.pin_bit_mask = (1ULL << kEpdPower) | (1ULL << kAudioPower) |
                        (1ULL << kVbatPower);
  config.pull_down_en = GPIO_PULLDOWN_DISABLE;
  config.pull_up_en = GPIO_PULLUP_ENABLE;
  config.intr_type = GPIO_INTR_DISABLE;
  gpio_config(&config);

  // P0 does not use audio; keep the amplifier rail off to save power.
  power_audio_off();
}

void power_hold_through_sleep() {
  // Only the VBAT latch matters for survival; holding the EPD rail too keeps
  // it from floating while the panel is unpowered.
  gpio_hold_en(kVbatPower);
  gpio_hold_en(kEpdPower);
  gpio_deep_sleep_hold_en();
}

void power_release_hold() {
  gpio_hold_dis(kVbatPower);
  gpio_hold_dis(kEpdPower);
  gpio_deep_sleep_hold_dis();
}

void power_epd_on() { gpio_set_level(kEpdPower, 0); }    // active-low
void power_epd_off() { gpio_set_level(kEpdPower, 1); }
void power_vbat_on() { gpio_set_level(kVbatPower, 1); }  // active-high
void power_audio_on() { gpio_set_level(kAudioPower, 0); }   // active-low
void power_audio_off() { gpio_set_level(kAudioPower, 1); }

}  // namespace board
