#include "board_power.hpp"

#include "driver/gpio.h"
#include "e1002_pins.h"

namespace board {
namespace {

struct Pin {
  int pin;
  int level;  // 睡眠中要保持的電位
};
constexpr Pin kHeld[] = {
    {E1002_PIN_EPD_RST, 1},  // 低有效的重置：保持高，面板留在 DSLP
    {E1002_PIN_EPD_CS, 1},
    {E1002_PIN_LED, 1},       // 低有效：熄
    {E1002_PIN_VBAT_EN, 0},   // 量測電路斷電
    {E1002_PIN_SD_EN, 0},     // SD 卡斷電
};

}  // namespace

void power_init() {
  gpio_config_t c = {};
  c.mode = GPIO_MODE_OUTPUT;
  for (const Pin &p : kHeld) {
    c.pin_bit_mask |= 1ULL << p.pin;
  }
  gpio_config(&c);
  for (const Pin &p : kHeld) {
    gpio_set_level(static_cast<gpio_num_t>(p.pin), p.level);   // 先寫暫存值
  }
  for (const Pin &p : kHeld) {
    gpio_hold_dis(static_cast<gpio_num_t>(p.pin));              // 再放開上一次睡眠的鎖
  }
  gpio_deep_sleep_hold_dis();
}

void power_hold_through_sleep() {
  for (const Pin &p : kHeld) {
    gpio_set_level(static_cast<gpio_num_t>(p.pin), p.level);
    gpio_hold_en(static_cast<gpio_num_t>(p.pin));
  }
  gpio_deep_sleep_hold_en();
}

}  // namespace board
