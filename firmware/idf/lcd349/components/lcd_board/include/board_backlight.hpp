#pragma once
// 背光（2026-11-19 起真的驅動）：LCD_BL＝GPIO8，低電位有效，LEDC PWM 50 kHz／8 bit。
//   duty 0   ＝腳位恆為低＝全亮（開機沒驅動、浮接時面板也是亮的，和這個極性一致）
//   duty 255 ＝腳位幾乎恆為高＝全暗
// 為什麼要有這一層：AXS15231B 的 DISPOFF 只管面板本身，背光是獨立的 LED 升壓，DISPOFF 關不掉
// （真機 log 顯示 5 小時前就 display off，面板卻一直亮著）。display_off／display_on 會順帶呼叫這裡。
// 腳位只有一份：boards/waveshare-esp32-s3-touch-lcd-3.49.toml 的 [pins.lcd] backlight_pwm（tests 對照這個常數）。
// 背光升壓的 EN 腳（BL_EN）接 TCA9554 的 EXIO1：一律不碰（動 EXIO1 會殺背光，見 SOURCE.md），只用 GPIO8。
// 深睡：睡著時 GPIO8 會浮接而背光又亮起來，所以睡前要 backlight_hold_for_sleep()，把腳位鎖在高電位（暗）。
// 醒來後 backlight_init() 會先解除這個鎖再交給 LEDC。
#include <cstdint>

#include "driver/gpio.h"

namespace board {

inline constexpr gpio_num_t kBacklightGpio = GPIO_NUM_8;  // toml: pins.lcd.backlight_pwm
inline constexpr uint32_t kBacklightDutyOn = 0;           // 低電位有效：duty 0＝全亮
inline constexpr uint32_t kBacklightDutyOff = 255;        // 8 bit 的最大值＝全暗

// 解除深睡留下的 hold，設定 LEDC，初始 duty 全亮（開機不閃黑）。
bool backlight_init();
void backlight_on();
void backlight_off();
// 深睡前呼叫：關背光、把 GPIO8 輸出鎖在高電位（gpio_hold_en＋gpio_deep_sleep_hold_en），睡著時不會浮接而亮起來。
void backlight_hold_for_sleep();

}  // namespace board
