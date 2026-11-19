#pragma once
// 背光（V2 官方 ESP-IDF/11_FactoryProgram 的做法；腳位出處與撤回紀錄見 SOURCE.md）：
//   背光是一條 on/off 線，不是調光。亮滅一律用 TCA9554 的 BL_EN（EXIO1）。
//   GPIO42（EXAMPLE_PIN_NUM_BK_LIGHT）在 display_init 最開頭設成輸出＋下拉、拉低一次，之後不再碰。
//   沒有任何 PWM／LEDC。GPIO8 在 V2 是 TCA9554 的中斷腳（EXIO_INT），不是背光；0xff-x 的反相公式是官方包裡沒被呼叫的
//   lcd_bl_pwm_bsp 範例，不適用（SOURCE.md 已撤回）。
// 面板完全起來之後才開（display_on：先 DISPON 再開背光）；display_off：先關背光再 DISPOFF。
// 深睡：TCA9554 在 ESP 深睡時仍有電，BL_EN 的輸出狀態會保留，所以睡前 backlight_off 就夠；不需要 GPIO hold。
#include "driver/gpio.h"

namespace board {

inline constexpr gpio_num_t kBacklightPinGpio = GPIO_NUM_42;  // toml: pins.lcd.backlight_idle_gpio

// GPIO42：輸出、下拉、拉低。display_init 最開頭呼叫，只做一次（再呼叫是 no-op）。
bool backlight_init();
// TCA9554 BL_EN 拉高／拉低。擴充器沒起來時什麼都不做（回 false）。
bool backlight_on();
bool backlight_off();

}  // namespace board
