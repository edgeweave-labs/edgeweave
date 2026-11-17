// 按鍵：BOOT（GPIO0，低電位有效）。標準 strapping 腳，B 段要在真機確認鍵存在且是這支腳。
#include "board_buttons.hpp"

#include "driver/gpio.h"

namespace board {
namespace {

constexpr gpio_num_t kBoot = GPIO_NUM_0;

}  // namespace

void buttons_init() {
  gpio_config_t config = {};
  config.mode = GPIO_MODE_INPUT;
  config.pin_bit_mask = 1ULL << kBoot;
  config.pull_up_en = GPIO_PULLUP_ENABLE;
  config.pull_down_en = GPIO_PULLDOWN_DISABLE;
  config.intr_type = GPIO_INTR_DISABLE;  // 輪詢就好；深睡喚醒用 ext1
  gpio_config(&config);
}

bool boot_pressed() { return gpio_get_level(kBoot) == 0; }  // active-low

}  // namespace board
