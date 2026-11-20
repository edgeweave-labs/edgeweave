#pragma once
// 背光：BL_EN（TCA9554 EXIO1）管亮滅，GPIO42 的 LEDC PWM 管亮度。腳位出處與撤回紀錄見 SOURCE.md。
//
// 出處（V2 官方 repo，只用這一版）：
//   [V2] waveshareteam/ESP32-S3-Touch-LCD-3.49-V2@1c157e6 ESP-IDF/09_LVGL_V8_Test lcd_bl_pwm_bsp.c
//     符號 lcd_bl_pwm_bsp_init：LEDC_LOW_SPEED_MODE、LEDC_TIMER_8_BIT、50 kHz、gpio_num = EXAMPLE_PIN_NUM_BK_LIGHT；
//     符號 setUpduty：ledc_set_duty + ledc_update_duty。lcd_bl_pwm_bsp.h 的 LCD_PWM_MODE_x = (0xff - x)：低電位有效，
//     duty 0 最亮、255 最暗（LCD_PWM_MODE_255 = duty 0 是開機的值）。
//   [V2] 同 repo 同版 ESP-IDF/09_LVGL_V8_Test main/user_config.h：EXAMPLE_PIN_NUM_BK_LIGHT = GPIO_NUM_42。
//   [V2] 同 repo 同版 ESP-IDF/11_FactoryProgram（出貨韌體）：main/main.cpp example_lcd_pwm_off_early 先把 GPIO42 拉低一次；
//     components/user_app/user_app.cpp 的 user_app_init 呼叫 lcd_bl_pwm_bsp_init(LCD_PWM_MODE_255)，亮度滑桿事件呼叫 setUpduty(0xff - value)。
//     （舊的「背光只有開關、不要在任何腳上跑 PWM」只看了 11_FactoryProgram/main/main.cpp，沒看同一個 repo 的 user_app 元件：已撤回。）
//
// 做法：開機先把 GPIO42 拉低（＝最亮、和官方一樣），緊接著交給 LEDC，duty 用記住的亮度。BL_EN 仍負責亮滅，面板第一幀畫好之後才開
// （display_on：先 DISPON 再開背光）；display_off：先關背光再 DISPOFF。
// 亮度 level 5–100（契約 display.backlight）：duty = 255 - round(level * 255 / 100)；level 100 → duty 0（恆為低電位）＝最亮。
// 亮度記在 RTC 記憶體，深睡醒來沿用；冷開機（RTC 內容無效）是 100。
// 深睡：TCA9554 在 ESP 深睡時仍有電，BL_EN 的輸出狀態會保留，所以睡前 backlight_off 就夠；不需要 GPIO hold，LEDC 睡著就停。
// GPIO8 在 V2 是 TCA9554 的中斷腳（EXIO_INT），不是背光（V1 才是）。
#include <cstdint>

#include "driver/gpio.h"

namespace board {

inline constexpr gpio_num_t kBacklightPinGpio = GPIO_NUM_42;  // toml: pins.lcd.backlight_idle_gpio；[V2] EXAMPLE_PIN_NUM_BK_LIGHT
inline constexpr uint32_t kPwmHz = 50 * 1000;                 // [V2] lcd_bl_pwm_bsp.c lcd_bl_pwm_bsp_init：.freq_hz = 50 * 1000
inline constexpr int kLevelMin = 5;                           // toml: display.backlight spec.min_level（EdgeWeave 的下限，不是官方數字）
inline constexpr int kLevelMax = 100;

// 低電位有效：duty = 255 - round(level * 255 / 100)（[V2] LCD_PWM_MODE_x = 0xff - x）。level 超出 1–100 時夾進去，只給內部防呆；
// 對外的範圍檢查在 node_core（讀 spec.min_level）。
constexpr uint32_t backlight_duty(int level) {
  const int l = level < 1 ? 1 : (level > kLevelMax ? kLevelMax : level);
  return static_cast<uint32_t>(255 - (l * 255 + 50) / 100);
}

// GPIO42：輸出、下拉、拉低，然後交給 LEDC（50 kHz、8 bit、記住的亮度）。display_init 最開頭呼叫，只做一次（再呼叫是 no-op）。
bool backlight_init();
// TCA9554 BL_EN 拉高／拉低。擴充器沒起來時什麼都不做（回 false）。
bool backlight_on();
bool backlight_off();
// 亮度（5–100）。set 寫進 RTC 記憶體並立刻生效；LEDC 還沒起來（backlight_init 之前或失敗）時只記著，起來時套用。範圍外回 false、不改。
bool backlight_set_level(int level);
int backlight_level();

}  // namespace board
