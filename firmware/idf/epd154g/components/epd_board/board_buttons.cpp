// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/board_buttons.cpp).
// Local changes: removed the gesture classifier (button_gesture), the press-count ISR latch and wait_for_boot_tap; EdgeWeave only needs button init, the ext1 wake arming, and boot_pressed()/pwr_pressed().
#include "board_buttons.hpp"

#include "driver/gpio.h"
#include "driver/rtc_io.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

constexpr gpio_num_t kBoot = GPIO_NUM_0;
constexpr gpio_num_t kPwr = GPIO_NUM_18;

}  // namespace

void buttons_init() {
  gpio_config_t config = {};
  config.mode = GPIO_MODE_INPUT;
  config.pin_bit_mask = (1ULL << kBoot) | (1ULL << kPwr);
  config.pull_up_en = GPIO_PULLUP_ENABLE;
  config.pull_down_en = GPIO_PULLDOWN_DISABLE;
  config.intr_type = GPIO_INTR_DISABLE;  // EdgeWeave polls the button; wake-up is ext1 (see buttons_arm_wake)
  gpio_config(&config);
}

void buttons_arm_wake() {
  // A normal GPIO pull-up does NOT survive deep sleep — the pad is handed to
  // the RTC domain, which has its own pull configuration. Without this GPIO0
  // floats low while asleep, ext1 sees its own wake condition immediately, and
  // the board spins in a boot loop that drains the battery instead of sleeping.
  rtc_gpio_pullup_en(kBoot);
  rtc_gpio_pulldown_dis(kBoot);
}

bool boot_pressed() { return gpio_get_level(kBoot) == 0; }  // active-low
bool pwr_pressed() { return gpio_get_level(kPwr) == 0; }

}  // namespace board
